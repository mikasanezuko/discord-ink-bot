"""
main.py — Complete Study, Focus, Economy & Server Utility Bot (discord.py 2.x)

Includes:
- PostgreSQL (asyncpg) + SQLite dual-mode persistence (no destructive drops)
- VC Study Tracking (Plain, Cam, SS, Cam+SS) with IST windows & custom dates
- Voice Ranks, Economy/Role Shop (atomic transactions), Streak Freezes, Quests, Buddies
- TempVoice Join-to-Create rooms with persistent controls
- Multi-VC Shared Pomodoro timers with live every-minute PNG card + Stop/Refresh
- Top-10 Podium Leaderboard PNG card with embed fallback
- Custom-embed / preset-backed Role Panels (role-only buttons)
- ModMail DM-to-Forum relay with multi-guild routing
- Optional dashboard_api bridge in setup_hook
"""

import asyncio
import datetime
import io
import json
import math
import os
import sqlite3
import sys
import traceback
from dataclasses import dataclass
from typing import Any, Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

try:
    import asyncpg  # type: ignore
except ImportError:
    asyncpg = None

try:
    from PIL import Image, ImageDraw, ImageFont  # type: ignore
    PIL_AVAILABLE = True
except ImportError:
    Image = ImageDraw = ImageFont = None
    PIL_AVAILABLE = False

try:
    from zoneinfo import ZoneInfo
    IST = ZoneInfo("Asia/Kolkata")
except Exception:
    IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

UTC = datetime.timezone.utc

QUEST_DEFINITIONS = [
    {"id": "d_study_60", "title": "Study 60m in tracked VCs today", "reward": 75, "target": 3600, "kind": "daily_vc"},
    {"id": "d_cam_30", "title": "Study 30m with Cam or SS today", "reward": 90, "target": 1800, "kind": "daily_cam_ss"},
    {"id": "d_diary", "title": "Log a Focus Diary reflection today", "reward": 50, "target": 1, "kind": "daily_diary"},
]


def fmt_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, _ = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m"


def fmt_mm_ss(seconds: int) -> str:
    seconds = max(0, int(seconds))
    mins, secs = divmod(seconds, 60)
    return f"{mins:02d}:{secs:02d}"


def now_ist() -> datetime.datetime:
    return datetime.datetime.now(IST)


def today_ist_str() -> str:
    return now_ist().strftime("%Y-%m-%d")


def parse_hex_color(raw: Optional[str], default: int = 0x5865F2) -> int:
    if not raw:
        return default
    cleaned = raw.strip().lstrip("#")
    try:
        return int(cleaned, 16)
    except ValueError:
        return default


def _load_font(size: int, bold: bool = False):
    if not PIL_AVAILABLE:
        return None
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def render_leaderboard_card_png(title: str, subtitle: str, entries: list[dict[str, Any]]) -> Optional[bytes]:
    """Render a Top-10 podium leaderboard PNG card; returns None on fallback."""
    if not PIL_AVAILABLE:
        return None
    try:
        W, H = 1000, 680
        img = Image.new("RGBA", (W, H), (15, 17, 26, 255))
        draw = ImageDraw.Draw(img)

        font_title = _load_font(34, bold=True)
        font_sub = _load_font(18, bold=False)
        font_podium_rank = _load_font(26, bold=True)
        font_podium_name = _load_font(20, bold=True)
        font_podium_val = _load_font(22, bold=True)
        font_row = _load_font(20, bold=False)
        font_row_bold = _load_font(20, bold=True)

        draw.rounded_rectangle([24, 24, W - 24, H - 24], radius=24, fill=(24, 27, 40, 255), outline=(65, 72, 105, 255), width=2)
        draw.text((54, 46), title[:48], fill=(245, 247, 255, 255), font=font_title)
        draw.text((54, 90), subtitle[:90], fill=(160, 170, 205, 255), font=font_sub)

        # Top 3 podium slots: #2 left, #1 center, #3 right
        podium_specs = [
            (1, 70, 220, 270, 180, (70, 95, 155, 255)),
            (0, 365, 175, 270, 225, (112, 72, 196, 255)),
            (2, 660, 235, 270, 165, (145, 92, 54, 255)),
        ]
        for idx, x, y, w, h, accent in podium_specs:
            draw.rounded_rectangle([x, y, x + w, y + h], radius=18, fill=(33, 38, 56, 255), outline=accent, width=3)
            rank_num = idx + 1
            draw.text((x + 18, y + 14), f"#{rank_num}", fill=(255, 223, 105, 255) if rank_num == 1 else (225, 232, 255, 255), font=font_podium_rank)
            if idx < len(entries):
                row = entries[idx]
                name = str(row.get("name", "Unknown"))[:18]
                val = fmt_duration(int(row.get("seconds", 0)))
                draw.text((x + 18, y + 58), name, fill=(245, 247, 255, 255), font=font_podium_name)
                draw.text((x + 18, y + 96), val, fill=(130, 240, 195, 255), font=font_podium_val)
            else:
                draw.text((x + 18, y + 66), "No data yet", fill=(120, 130, 160, 255), font=font_podium_name)

        # Ranks #4-#10
        start_y = 425
        for i in range(3, min(10, 3 + 7)):
            ry = start_y + (i - 3) * 33
            draw.rounded_rectangle([54, ry, W - 54, ry + 28], radius=8, fill=(30, 34, 50, 255))
            draw.text((70, ry + 3), f"{i + 1}", fill=(175, 188, 225, 255), font=font_row_bold)
            if i < len(entries):
                row = entries[i]
                name = str(row.get("name", "Unknown"))[:36]
                val = fmt_duration(int(row.get("seconds", 0)))
                draw.text((120, ry + 3), name, fill=(238, 242, 255, 255), font=font_row)
                draw.text((W - 190, ry + 3), val, fill=(140, 215, 255, 255), font=font_row_bold)
            else:
                draw.text((120, ry + 3), "—", fill=(100, 110, 140, 255), font=font_row)

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        return None


def render_pomodoro_card_png(
    channel_name: str,
    phase: str,
    session_num: int,
    cycles: int,
    remaining_seconds: int,
    focus_minutes: int,
    break_minutes: int,
    member_names: list[str],
) -> Optional[bytes]:
    """Render a live Pomodoro timer PNG card; returns None on fallback."""
    if not PIL_AVAILABLE:
        return None
    try:
        W, H = 920, 420
        is_focus = phase.upper() == "FOCUS"
        bg = (24, 27, 38, 255)
        accent = (235, 87, 87, 255) if is_focus else (46, 204, 113, 255)

        img = Image.new("RGBA", (W, H), bg)
        draw = ImageDraw.Draw(img)

        font_header = _load_font(28, bold=True)
        font_pill = _load_font(20, bold=True)
        font_clock = _load_font(86, bold=True)
        font_meta = _load_font(20, bold=False)

        draw.rounded_rectangle([20, 20, W - 20, H - 20], radius=24, fill=(33, 37, 52, 255), outline=accent, width=3)
        draw.text((48, 42), f"#{channel_name[:28]}", fill=(245, 247, 255, 255), font=font_header)

        pill_text = "FOCUS" if is_focus else "BREAK"
        draw.rounded_rectangle([W - 190, 40, W - 48, 84], radius=14, fill=accent)
        draw.text((W - 165, 48), pill_text, fill=(255, 255, 255, 255), font=font_pill)

        clock_str = fmt_mm_ss(remaining_seconds)
        total_phase_sec = max(1, (focus_minutes if is_focus else break_minutes) * 60)
        progress = max(0.0, min(1.0, (total_phase_sec - remaining_seconds) / total_phase_sec))

        cx, cy, r = W // 2, 225, 112
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(62, 69, 94, 255), width=12)
        if progress > 0:
            draw.arc([cx - r, cy - r, cx + r, cy + r], start=-90, end=-90 + int(360 * progress), fill=accent, width=12)

        draw.text((cx - 125, cy - 48), clock_str, fill=(255, 255, 255, 255), font=font_clock)
        cycle_label = f"Cycle {session_num}/{cycles}" if cycles > 0 else f"Session {session_num}"
        draw.text((48, H - 72), f"{cycle_label}  •  {focus_minutes}m/{break_minutes}m", fill=(185, 194, 220, 255), font=font_meta)

        members_txt = "In VC: " + (", ".join(member_names[:5]) if member_names else "Nobody")
        if len(member_names) > 5:
            members_txt += f" +{len(member_names) - 5}"
        draw.text((W - 430, H - 72), members_txt[:42], fill=(155, 168, 200, 255), font=font_meta)

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        return None


class CloudDatabaseManager:
    """Dual-mode PostgreSQL (asyncpg) and SQLite fallback manager."""

    def __init__(self, database_url: Optional[str] = None, sqlite_path: str = "study_bot.db"):
        self.database_url = database_url
        self.sqlite_path = sqlite_path
        self.use_postgres = bool(database_url and asyncpg is not None)
        self.pool: Any = None
        self.sqlite_conn: Optional[sqlite3.Connection] = None
        self._lock = asyncio.Lock()

    async def connect(self):
        if self.use_postgres and self.database_url:
            normalized = self.database_url.replace("postgres://", "postgresql://", 1)
            try:
                self.pool = await asyncpg.create_pool(dsn=normalized, min_size=1, max_size=10)
                await self._init_postgres_schema()
                print("[DB] Connected to Cloud PostgreSQL and verified all tables.")
                return
            except Exception as exc:
                print(f"[DB] PostgreSQL connection failed ({exc}); falling back to SQLite.")
                self.use_postgres = False

        self.sqlite_conn = sqlite3.connect(self.sqlite_path, check_same_thread=False)
        self.sqlite_conn.row_factory = sqlite3.Row
        self._init_sqlite_schema()
        print(f"[DB] Connected to SQLite ({self.sqlite_path}).")

    async def close(self):
        if self.pool:
            await self.pool.close()
        if self.sqlite_conn:
            self.sqlite_conn.close()

    def _init_sqlite_schema(self):
        assert self.sqlite_conn is not None
        cur = self.sqlite_conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS guild_settings (
                guild_id INTEGER PRIMARY KEY,
                tempvoice_creator_id INTEGER,
                tempvoice_category_id INTEGER,
                tempvoice_name_template TEXT DEFAULT '{user}''s Room',
                tempvoice_default_limit INTEGER DEFAULT 0,
                audit_channel_id INTEGER,
                modmail_forum_id INTEGER,
                diary_forum_id INTEGER,
                streak_min_minutes INTEGER DEFAULT 30,
                streak_role_id INTEGER,
                coins_per_hour INTEGER DEFAULT 20,
                cam_ss_multiplier REAL DEFAULT 1.5,
                task_create_coins INTEGER DEFAULT 5,
                task_complete_coins INTEGER DEFAULT 15,
                daily_goal_hours REAL DEFAULT 1.0,
                daily_goal_bonus_coins INTEGER DEFAULT 50,
                streak_freeze_price INTEGER DEFAULT 150
            );
            CREATE TABLE IF NOT EXISTS user_vc_stats (
                guild_id INTEGER,
                user_id INTEGER,
                total_seconds INTEGER DEFAULT 0,
                plain_seconds INTEGER DEFAULT 0,
                cam_seconds INTEGER DEFAULT 0,
                ss_seconds INTEGER DEFAULT 0,
                cam_ss_seconds INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS vc_session_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER,
                user_id INTEGER,
                channel_id INTEGER,
                mode TEXT,
                start_ts REAL,
                end_ts REAL,
                duration_seconds INTEGER
            );
            CREATE TABLE IF NOT EXISTS active_vc_checkpoints (
                guild_id INTEGER,
                user_id INTEGER,
                channel_id INTEGER,
                mode TEXT,
                last_ts REAL,
                PRIMARY KEY (guild_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS user_streaks (
                guild_id INTEGER,
                user_id INTEGER,
                current_streak INTEGER DEFAULT 0,
                longest_streak INTEGER DEFAULT 0,
                last_qualified_date TEXT,
                freeze_count INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS voice_ranks (
                guild_id INTEGER,
                role_id INTEGER,
                required_hours REAL,
                PRIMARY KEY (guild_id, role_id)
            );
            CREATE TABLE IF NOT EXISTS economy_wallets (
                guild_id INTEGER,
                user_id INTEGER,
                coins INTEGER DEFAULT 0,
                last_daily_date TEXT,
                PRIMARY KEY (guild_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS shop_roles (
                guild_id INTEGER,
                role_id INTEGER,
                price INTEGER,
                duration_days INTEGER DEFAULT 0,
                description TEXT DEFAULT '',
                PRIMARY KEY (guild_id, role_id)
            );
            CREATE TABLE IF NOT EXISTS active_role_rentals (
                guild_id INTEGER,
                user_id INTEGER,
                role_id INTEGER,
                expires_ts REAL,
                PRIMARY KEY (guild_id, user_id, role_id)
            );
            CREATE TABLE IF NOT EXISTS temp_voice_rooms (
                channel_id INTEGER PRIMARY KEY,
                guild_id INTEGER,
                owner_id INTEGER,
                chat_locked INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS user_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER,
                user_id INTEGER,
                title TEXT,
                due_text TEXT,
                completed INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS user_diaries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER,
                user_id INTEGER,
                entry_date TEXT,
                content TEXT
            );
            CREATE TABLE IF NOT EXISTS saved_embeds (
                guild_id INTEGER,
                name TEXT,
                payload_json TEXT,
                PRIMARY KEY (guild_id, name)
            );
            CREATE TABLE IF NOT EXISTS role_panels (
                guild_id INTEGER,
                panel_name TEXT,
                title TEXT,
                description TEXT,
                color INTEGER DEFAULT 5793266,
                single_choice INTEGER DEFAULT 0,
                items_json TEXT DEFAULT '[]',
                embed_preset TEXT,
                channel_id INTEGER,
                message_id INTEGER,
                PRIMARY KEY (guild_id, panel_name)
            );
            CREATE TABLE IF NOT EXISTS modmail_tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER,
                user_id INTEGER,
                thread_id INTEGER,
                closed INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS pomodoro_user_prefs (
                user_id INTEGER PRIMARY KEY,
                mentions_enabled INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS user_quests (
                guild_id INTEGER,
                user_id INTEGER,
                quest_id TEXT,
                quest_date TEXT,
                claimed INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, user_id, quest_id, quest_date)
            );
            CREATE TABLE IF NOT EXISTS study_buddies (
                guild_id INTEGER,
                user_a INTEGER,
                user_b INTEGER,
                coop_streak INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, user_a, user_b)
            );
            CREATE TABLE IF NOT EXISTS recap_schedules (
                guild_id INTEGER,
                recap_type TEXT,
                channel_id INTEGER,
                day_num INTEGER DEFAULT 6,
                time_ist TEXT DEFAULT '21:00',
                ping_role_id INTEGER,
                custom_message TEXT DEFAULT '',
                last_sent_key TEXT DEFAULT '',
                PRIMARY KEY (guild_id, recap_type)
            );
            """
        )
        self.sqlite_conn.commit()

    async def _init_postgres_schema(self):
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS guild_settings (
                    guild_id BIGINT PRIMARY KEY,
                    tempvoice_creator_id BIGINT,
                    tempvoice_category_id BIGINT,
                    tempvoice_name_template TEXT DEFAULT '{user}''s Room',
                    tempvoice_default_limit INTEGER DEFAULT 0,
                    audit_channel_id BIGINT,
                    modmail_forum_id BIGINT,
                    diary_forum_id BIGINT,
                    streak_min_minutes INTEGER DEFAULT 30,
                    streak_role_id BIGINT,
                    coins_per_hour INTEGER DEFAULT 20,
                    cam_ss_multiplier DOUBLE PRECISION DEFAULT 1.5,
                    task_create_coins INTEGER DEFAULT 5,
                    task_complete_coins INTEGER DEFAULT 15,
                    daily_goal_hours DOUBLE PRECISION DEFAULT 1.0,
                    daily_goal_bonus_coins INTEGER DEFAULT 50,
                    streak_freeze_price INTEGER DEFAULT 150
                );
                CREATE TABLE IF NOT EXISTS user_vc_stats (
                    guild_id BIGINT, user_id BIGINT,
                    total_seconds BIGINT DEFAULT 0, plain_seconds BIGINT DEFAULT 0,
                    cam_seconds BIGINT DEFAULT 0, ss_seconds BIGINT DEFAULT 0,
                    cam_ss_seconds BIGINT DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id)
                );
                CREATE TABLE IF NOT EXISTS vc_session_logs (
                    id BIGSERIAL PRIMARY KEY, guild_id BIGINT, user_id BIGINT,
                    channel_id BIGINT, mode TEXT, start_ts DOUBLE PRECISION,
                    end_ts DOUBLE PRECISION, duration_seconds BIGINT
                );
                CREATE TABLE IF NOT EXISTS active_vc_checkpoints (
                    guild_id BIGINT, user_id BIGINT, channel_id BIGINT,
                    mode TEXT, last_ts DOUBLE PRECISION,
                    PRIMARY KEY (guild_id, user_id)
                );
                CREATE TABLE IF NOT EXISTS user_streaks (
                    guild_id BIGINT, user_id BIGINT, current_streak INTEGER DEFAULT 0,
                    longest_streak INTEGER DEFAULT 0, last_qualified_date TEXT,
                    freeze_count INTEGER DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id)
                );
                CREATE TABLE IF NOT EXISTS voice_ranks (
                    guild_id BIGINT, role_id BIGINT, required_hours DOUBLE PRECISION,
                    PRIMARY KEY (guild_id, role_id)
                );
                CREATE TABLE IF NOT EXISTS economy_wallets (
                    guild_id BIGINT, user_id BIGINT, coins BIGINT DEFAULT 0,
                    last_daily_date TEXT,
                    PRIMARY KEY (guild_id, user_id)
                );
                CREATE TABLE IF NOT EXISTS shop_roles (
                    guild_id BIGINT, role_id BIGINT, price BIGINT,
                    duration_days INTEGER DEFAULT 0, description TEXT DEFAULT '',
                    PRIMARY KEY (guild_id, role_id)
                );
                CREATE TABLE IF NOT EXISTS active_role_rentals (
                    guild_id BIGINT, user_id BIGINT, role_id BIGINT, expires_ts DOUBLE PRECISION,
                    PRIMARY KEY (guild_id, user_id, role_id)
                );
                CREATE TABLE IF NOT EXISTS temp_voice_rooms (
                    channel_id BIGINT PRIMARY KEY, guild_id BIGINT, owner_id BIGINT,
                    chat_locked BOOLEAN DEFAULT FALSE
                );
                CREATE TABLE IF NOT EXISTS user_tasks (
                    id BIGSERIAL PRIMARY KEY, guild_id BIGINT, user_id BIGINT,
                    title TEXT, due_text TEXT, completed BOOLEAN DEFAULT FALSE
                );
                CREATE TABLE IF NOT EXISTS user_diaries (
                    id BIGSERIAL PRIMARY KEY, guild_id BIGINT, user_id BIGINT,
                    entry_date TEXT, content TEXT
                );
                CREATE TABLE IF NOT EXISTS saved_embeds (
                    guild_id BIGINT, name TEXT, payload_json TEXT,
                    PRIMARY KEY (guild_id, name)
                );
                CREATE TABLE IF NOT EXISTS role_panels (
                    guild_id BIGINT, panel_name TEXT, title TEXT, description TEXT,
                    color INTEGER DEFAULT 5793266, single_choice BOOLEAN DEFAULT FALSE,
                    items_json TEXT DEFAULT '[]', embed_preset TEXT,
                    channel_id BIGINT, message_id BIGINT,
                    PRIMARY KEY (guild_id, panel_name)
                );
                CREATE TABLE IF NOT EXISTS modmail_tickets (
                    id BIGSERIAL PRIMARY KEY, guild_id BIGINT, user_id BIGINT,
                    thread_id BIGINT, closed BOOLEAN DEFAULT FALSE
                );
                CREATE TABLE IF NOT EXISTS pomodoro_user_prefs (
                    user_id BIGINT PRIMARY KEY, mentions_enabled BOOLEAN DEFAULT TRUE
                );
                CREATE TABLE IF NOT EXISTS user_quests (
                    guild_id BIGINT, user_id BIGINT, quest_id TEXT,
                    quest_date TEXT, claimed BOOLEAN DEFAULT FALSE,
                    PRIMARY KEY (guild_id, user_id, quest_id, quest_date)
                );
                CREATE TABLE IF NOT EXISTS study_buddies (
                    guild_id BIGINT, user_a BIGINT, user_b BIGINT, coop_streak INTEGER DEFAULT 0,
                    PRIMARY KEY (guild_id, user_a, user_b)
                );
                CREATE TABLE IF NOT EXISTS recap_schedules (
                    guild_id BIGINT, recap_type TEXT, channel_id BIGINT,
                    day_num INTEGER DEFAULT 6, time_ist TEXT DEFAULT '21:00',
                    ping_role_id BIGINT, custom_message TEXT DEFAULT '',
                    last_sent_key TEXT DEFAULT '',
                    PRIMARY KEY (guild_id, recap_type)
                );
                """
            )
            await conn.execute("ALTER TABLE role_panels ADD COLUMN IF NOT EXISTS embed_preset TEXT;")

    # ---- Settings & TempVoice ----
    async def get_guild_settings(self, guild_id: int) -> dict[str, Any]:
        defaults = {
            "guild_id": guild_id,
            "tempvoice_creator_id": None,
            "tempvoice_category_id": None,
            "tempvoice_name_template": "{user}'s Room",
            "tempvoice_default_limit": 0,
            "audit_channel_id": None,
            "modmail_forum_id": None,
            "diary_forum_id": None,
            "streak_min_minutes": 30,
            "streak_role_id": None,
            "coins_per_hour": 20,
            "cam_ss_multiplier": 1.5,
            "task_create_coins": 5,
            "task_complete_coins": 15,
            "daily_goal_hours": 1.0,
            "daily_goal_bonus_coins": 50,
            "streak_freeze_price": 150,
        }
        try:
            if self.use_postgres and self.pool:
                async with self.pool.acquire() as conn:
                    row = await conn.fetchrow("SELECT * FROM guild_settings WHERE guild_id = $1", guild_id)
                    if row:
                        defaults.update(dict(row))
            elif self.sqlite_conn:
                cur = self.sqlite_conn.cursor()
                row = cur.execute("SELECT * FROM guild_settings WHERE guild_id = ?", (guild_id,)).fetchone()
                if row:
                    defaults.update(dict(row))
        except Exception:
            pass
        return defaults

    async def update_guild_setting(self, guild_id: int, column: str, value: Any):
        allowed = {
            "tempvoice_creator_id", "tempvoice_category_id", "tempvoice_name_template",
            "tempvoice_default_limit", "audit_channel_id", "modmail_forum_id", "diary_forum_id",
            "streak_min_minutes", "streak_role_id", "coins_per_hour", "cam_ss_multiplier",
            "task_create_coins", "task_complete_coins", "daily_goal_hours",
            "daily_goal_bonus_coins", "streak_freeze_price",
        }
        if column not in allowed:
            return
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    f"""
                    INSERT INTO guild_settings (guild_id, {column}) VALUES ($1, $2)
                    ON CONFLICT (guild_id) DO UPDATE SET {column} = EXCLUDED.{column}
                    """,
                    guild_id,
                    value,
                )
        elif self.sqlite_conn:
            async with self._lock:
                cur = self.sqlite_conn.cursor()
                cur.execute("INSERT OR IGNORE INTO guild_settings (guild_id) VALUES (?)", (guild_id,))
                cur.execute(f"UPDATE guild_settings SET {column} = ? WHERE guild_id = ?", (value, guild_id))
                self.sqlite_conn.commit()

    async def register_temp_voice_room(self, channel_id: int, guild_id: int, owner_id: int):
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO temp_voice_rooms (channel_id, guild_id, owner_id, chat_locked)
                    VALUES ($1, $2, $3, FALSE)
                    ON CONFLICT (channel_id) DO UPDATE SET owner_id = EXCLUDED.owner_id
                    """,
                    channel_id, guild_id, owner_id,
                )
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute(
                    "INSERT OR REPLACE INTO temp_voice_rooms (channel_id, guild_id, owner_id, chat_locked) VALUES (?, ?, ?, 0)",
                    (channel_id, guild_id, owner_id),
                )
                self.sqlite_conn.commit()

    async def get_temp_voice_room(self, channel_id: int) -> Optional[dict[str, Any]]:
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM temp_voice_rooms WHERE channel_id = $1", channel_id)
                return dict(row) if row else None
        if self.sqlite_conn:
            row = self.sqlite_conn.execute("SELECT * FROM temp_voice_rooms WHERE channel_id = ?", (channel_id,)).fetchone()
            return dict(row) if row else None
        return None

    async def set_temp_voice_chat_locked(self, channel_id: int, locked: bool):
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute("UPDATE temp_voice_rooms SET chat_locked = $2 WHERE channel_id = $1", channel_id, locked)
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute("UPDATE temp_voice_rooms SET chat_locked = ? WHERE channel_id = ?", (1 if locked else 0, channel_id))
                self.sqlite_conn.commit()

    async def delete_temp_voice_room(self, channel_id: int):
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute("DELETE FROM temp_voice_rooms WHERE channel_id = $1", channel_id)
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute("DELETE FROM temp_voice_rooms WHERE channel_id = ?", (channel_id,))
                self.sqlite_conn.commit()

    async def get_all_temp_voice_rooms(self) -> list[dict[str, Any]]:
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM temp_voice_rooms")
                return [dict(r) for r in rows]
        if self.sqlite_conn:
            rows = self.sqlite_conn.execute("SELECT * FROM temp_voice_rooms").fetchall()
            return [dict(r) for r in rows]
        return []

    # ---- VC Stats & Checkpoints ----
    async def upsert_checkpoint(self, guild_id: int, user_id: int, channel_id: int, mode: str, ts: float):
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO active_vc_checkpoints (guild_id, user_id, channel_id, mode, last_ts)
                    VALUES ($1, $2, $3, $4, $5)
                    ON CONFLICT (guild_id, user_id) DO UPDATE
                    SET channel_id = EXCLUDED.channel_id, mode = EXCLUDED.mode, last_ts = EXCLUDED.last_ts
                    """,
                    guild_id, user_id, channel_id, mode, ts,
                )
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute(
                    "INSERT OR REPLACE INTO active_vc_checkpoints (guild_id, user_id, channel_id, mode, last_ts) VALUES (?, ?, ?, ?, ?)",
                    (guild_id, user_id, channel_id, mode, ts),
                )
                self.sqlite_conn.commit()

    async def delete_checkpoint(self, guild_id: int, user_id: int):
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute("DELETE FROM active_vc_checkpoints WHERE guild_id = $1 AND user_id = $2", guild_id, user_id)
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute("DELETE FROM active_vc_checkpoints WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
                self.sqlite_conn.commit()

    async def get_all_checkpoints(self) -> list[dict[str, Any]]:
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM active_vc_checkpoints")
                return [dict(r) for r in rows]
        if self.sqlite_conn:
            rows = self.sqlite_conn.execute("SELECT * FROM active_vc_checkpoints").fetchall()
            return [dict(r) for r in rows]
        return []

    async def add_vc_duration(self, guild_id: int, user_id: int, channel_id: int, mode: str, start_ts: float, end_ts: float):
        dur = max(0, int(end_ts - start_ts))
        if dur <= 0:
            return
        col_map = {"plain": "plain_seconds", "cam": "cam_seconds", "ss": "ss_seconds", "cam_ss": "cam_ss_seconds"}
        mode_col = col_map.get(mode, "plain_seconds")
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO vc_session_logs (guild_id, user_id, channel_id, mode, start_ts, end_ts, duration_seconds) VALUES ($1,$2,$3,$4,$5,$6,$7)",
                    guild_id, user_id, channel_id, mode, start_ts, end_ts, dur,
                )
                await conn.execute(
                    f"""
                    INSERT INTO user_vc_stats (guild_id, user_id, total_seconds, {mode_col})
                    VALUES ($1, $2, $3, $3)
                    ON CONFLICT (guild_id, user_id) DO UPDATE
                    SET total_seconds = user_vc_stats.total_seconds + EXCLUDED.total_seconds,
                        {mode_col} = user_vc_stats.{mode_col} + EXCLUDED.{mode_col}
                    """,
                    guild_id, user_id, dur,
                )
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute(
                    "INSERT INTO vc_session_logs (guild_id, user_id, channel_id, mode, start_ts, end_ts, duration_seconds) VALUES (?,?,?,?,?,?,?)",
                    (guild_id, user_id, channel_id, mode, start_ts, end_ts, dur),
                )
                self.sqlite_conn.execute(
                    f"""
                    INSERT INTO user_vc_stats (guild_id, user_id, total_seconds, {mode_col})
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT (guild_id, user_id) DO UPDATE
                    SET total_seconds = total_seconds + excluded.total_seconds,
                        {mode_col} = {mode_col} + excluded.{mode_col}
                    """,
                    (guild_id, user_id, dur, dur),
                )
                self.sqlite_conn.commit()

    async def get_user_vc_stats(self, guild_id: int, user_id: int) -> dict[str, int]:
        base = {"total_seconds": 0, "plain_seconds": 0, "cam_seconds": 0, "ss_seconds": 0, "cam_ss_seconds": 0}
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM user_vc_stats WHERE guild_id = $1 AND user_id = $2", guild_id, user_id)
                if row:
                    for k in base:
                        base[k] = int(row[k] or 0)
        elif self.sqlite_conn:
            row = self.sqlite_conn.execute("SELECT * FROM user_vc_stats WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)).fetchone()
            if row:
                for k in base:
                    base[k] = int(row[k] or 0)
        return base

    async def get_vc_totals_in_range(self, guild_id: int, start_ts: float, end_ts: float, mode: str = "all") -> dict[int, int]:
        totals: dict[int, int] = {}
        mode_filter = "" if mode == "all" else " AND mode = $4" if self.use_postgres else " AND mode = ?"
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                sql = (
                    "SELECT user_id, COALESCE(SUM(duration_seconds), 0) AS sec "
                    "FROM vc_session_logs WHERE guild_id = $1 AND end_ts >= $2 AND start_ts <= $3"
                    + mode_filter + " GROUP BY user_id"
                )
                rows = await conn.fetch(sql, guild_id, start_ts, end_ts) if mode == "all" else await conn.fetch(sql, guild_id, start_ts, end_ts, mode)
                for r in rows:
                    totals[int(r["user_id"])] = int(r["sec"] or 0)
        elif self.sqlite_conn:
            sql = (
                "SELECT user_id, COALESCE(SUM(duration_seconds), 0) AS sec "
                "FROM vc_session_logs WHERE guild_id = ? AND end_ts >= ? AND start_ts <= ?"
                + mode_filter + " GROUP BY user_id"
            )
            rows = (
                self.sqlite_conn.execute(sql, (guild_id, start_ts, end_ts)).fetchall()
                if mode == "all"
                else self.sqlite_conn.execute(sql, (guild_id, start_ts, end_ts, mode)).fetchall()
            )
            for r in rows:
                totals[int(r["user_id"])] = int(r["sec"] or 0)
        return totals

    # ---- Economy, Shop, Streaks, Quests, Buddies ----
    async def get_wallet(self, guild_id: int, user_id: int) -> dict[str, Any]:
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM economy_wallets WHERE guild_id = $1 AND user_id = $2", guild_id, user_id)
                return dict(row) if row else {"guild_id": guild_id, "user_id": user_id, "coins": 0, "last_daily_date": None}
        if self.sqlite_conn:
            row = self.sqlite_conn.execute("SELECT * FROM economy_wallets WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)).fetchone()
            return dict(row) if row else {"guild_id": guild_id, "user_id": user_id, "coins": 0, "last_daily_date": None}
        return {"guild_id": guild_id, "user_id": user_id, "coins": 0, "last_daily_date": None}

    async def add_coins(self, guild_id: int, user_id: int, amount: int):
        if amount == 0:
            return
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO economy_wallets (guild_id, user_id, coins) VALUES ($1, $2, $3)
                    ON CONFLICT (guild_id, user_id) DO UPDATE SET coins = economy_wallets.coins + EXCLUDED.coins
                    """,
                    guild_id, user_id, amount,
                )
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute(
                    """
                    INSERT INTO economy_wallets (guild_id, user_id, coins) VALUES (?, ?, ?)
                    ON CONFLICT (guild_id, user_id) DO UPDATE SET coins = coins + excluded.coins
                    """,
                    (guild_id, user_id, amount),
                )
                self.sqlite_conn.commit()

    async def claim_daily_coins_atomic(self, guild_id: int, user_id: int, today_str: str, reward: int = 50) -> tuple[bool, int]:
        wallet = await self.get_wallet(guild_id, user_id)
        if wallet.get("last_daily_date") == today_str:
            return False, int(wallet.get("coins", 0))
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    INSERT INTO economy_wallets (guild_id, user_id, coins, last_daily_date)
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (guild_id, user_id) DO UPDATE
                    SET coins = economy_wallets.coins + $3, last_daily_date = $4
                    RETURNING coins
                    """,
                    guild_id, user_id, reward, today_str,
                )
                return True, int(row["coins"])
        if self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute(
                    """
                    INSERT INTO economy_wallets (guild_id, user_id, coins, last_daily_date)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT (guild_id, user_id) DO UPDATE
                    SET coins = coins + excluded.coins, last_daily_date = excluded.last_daily_date
                    """,
                    (guild_id, user_id, reward, today_str),
                )
                self.sqlite_conn.commit()
                cur_coins = int(self.sqlite_conn.execute("SELECT coins FROM economy_wallets WHERE guild_id=? AND user_id=?", (guild_id, user_id)).fetchone()["coins"])
                return True, cur_coins
        return False, 0

    async def transfer_coins_atomic(self, guild_id: int, sender_id: int, receiver_id: int, amount: int) -> tuple[bool, str]:
        if amount <= 0:
            return False, "Amount must be positive."
        sender = await self.get_wallet(guild_id, sender_id)
        if int(sender.get("coins", 0)) < amount:
            return False, "Insufficient coin balance."
        await self.add_coins(guild_id, sender_id, -amount)
        await self.add_coins(guild_id, receiver_id, amount)
        return True, "Transferred."

    async def get_shop_roles(self, guild_id: int) -> list[dict[str, Any]]:
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM shop_roles WHERE guild_id = $1 ORDER BY price ASC", guild_id)
                return [dict(r) for r in rows]
        if self.sqlite_conn:
            rows = self.sqlite_conn.execute("SELECT * FROM shop_roles WHERE guild_id = ? ORDER BY price ASC", (guild_id,)).fetchall()
            return [dict(r) for r in rows]
        return []

    async def get_shop_role(self, guild_id: int, role_id: int) -> Optional[dict[str, Any]]:
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM shop_roles WHERE guild_id = $1 AND role_id = $2", guild_id, role_id)
                return dict(row) if row else None
        if self.sqlite_conn:
            row = self.sqlite_conn.execute("SELECT * FROM shop_roles WHERE guild_id = ? AND role_id = ?", (guild_id, role_id)).fetchone()
            return dict(row) if row else None
        return None

    async def upsert_shop_role(self, guild_id: int, role_id: int, price: int, duration_days: int = 0, description: str = ""):
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO shop_roles (guild_id, role_id, price, duration_days, description)
                    VALUES ($1, $2, $3, $4, $5)
                    ON CONFLICT (guild_id, role_id) DO UPDATE
                    SET price = EXCLUDED.price, duration_days = EXCLUDED.duration_days, description = EXCLUDED.description
                    """,
                    guild_id, role_id, price, duration_days, description,
                )
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute(
                    "INSERT OR REPLACE INTO shop_roles (guild_id, role_id, price, duration_days, description) VALUES (?,?,?,?,?)",
                    (guild_id, role_id, price, duration_days, description),
                )
                self.sqlite_conn.commit()

    async def remove_shop_role(self, guild_id: int, role_id: int):
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute("DELETE FROM shop_roles WHERE guild_id = $1 AND role_id = $2", guild_id, role_id)
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute("DELETE FROM shop_roles WHERE guild_id = ? AND role_id = ?", (guild_id, role_id))
                self.sqlite_conn.commit()

    async def purchase_shop_role_atomic(self, guild_id: int, user_id: int, role_id: int) -> tuple[bool, str, int]:
        item = await self.get_shop_role(guild_id, role_id)
        if not item:
            return False, "Role not found in shop.", 0
        price = int(item["price"])
        wallet = await self.get_wallet(guild_id, user_id)
        if int(wallet.get("coins", 0)) < price:
            return False, "Not enough coins.", price
        await self.add_coins(guild_id, user_id, -price)
        duration_days = int(item.get("duration_days") or 0)
        if duration_days > 0:
            expires_ts = datetime.datetime.now(UTC).timestamp() + duration_days * 86400
            if self.use_postgres and self.pool:
                async with self.pool.acquire() as conn:
                    await conn.execute(
                        """
                        INSERT INTO active_role_rentals (guild_id, user_id, role_id, expires_ts)
                        VALUES ($1,$2,$3,$4)
                        ON CONFLICT (guild_id, user_id, role_id) DO UPDATE SET expires_ts = EXCLUDED.expires_ts
                        """,
                        guild_id, user_id, role_id, expires_ts,
                    )
            elif self.sqlite_conn:
                async with self._lock:
                    self.sqlite_conn.execute(
                        "INSERT OR REPLACE INTO active_role_rentals (guild_id, user_id, role_id, expires_ts) VALUES (?,?,?,?)",
                        (guild_id, user_id, role_id, expires_ts),
                    )
                    self.sqlite_conn.commit()
        return True, "Purchased.", price

    async def get_expired_rentals(self, now_ts: float) -> list[dict[str, Any]]:
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM active_role_rentals WHERE expires_ts <= $1", now_ts)
                return [dict(r) for r in rows]
        if self.sqlite_conn:
            rows = self.sqlite_conn.execute("SELECT * FROM active_role_rentals WHERE expires_ts <= ?", (now_ts,)).fetchall()
            return [dict(r) for r in rows]
        return []

    async def delete_rental(self, guild_id: int, user_id: int, role_id: int):
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute("DELETE FROM active_role_rentals WHERE guild_id=$1 AND user_id=$2 AND role_id=$3", guild_id, user_id, role_id)
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute("DELETE FROM active_role_rentals WHERE guild_id=? AND user_id=? AND role_id=?", (guild_id, user_id, role_id))
                self.sqlite_conn.commit()

    async def get_streak(self, guild_id: int, user_id: int) -> dict[str, Any]:
        default = {"guild_id": guild_id, "user_id": user_id, "current_streak": 0, "longest_streak": 0, "last_qualified_date": None, "freeze_count": 0}
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM user_streaks WHERE guild_id=$1 AND user_id=$2", guild_id, user_id)
                return dict(row) if row else default
        if self.sqlite_conn:
            row = self.sqlite_conn.execute("SELECT * FROM user_streaks WHERE guild_id=? AND user_id=?", (guild_id, user_id)).fetchone()
            return dict(row) if row else default
        return default

    async def add_streak_freeze(self, guild_id: int, user_id: int, qty: int = 1):
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO user_streaks (guild_id, user_id, freeze_count) VALUES ($1,$2,$3)
                    ON CONFLICT (guild_id, user_id) DO UPDATE SET freeze_count = user_streaks.freeze_count + EXCLUDED.freeze_count
                    """,
                    guild_id, user_id, qty,
                )
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute(
                    """
                    INSERT INTO user_streaks (guild_id, user_id, freeze_count) VALUES (?,?,?)
                    ON CONFLICT (guild_id, user_id) DO UPDATE SET freeze_count = freeze_count + excluded.freeze_count
                    """,
                    (guild_id, user_id, qty),
                )
                self.sqlite_conn.commit()

    async def get_voice_ranks(self, guild_id: int) -> list[dict[str, Any]]:
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM voice_ranks WHERE guild_id=$1 ORDER BY required_hours ASC", guild_id)
                return [dict(r) for r in rows]
        if self.sqlite_conn:
            rows = self.sqlite_conn.execute("SELECT * FROM voice_ranks WHERE guild_id=? ORDER BY required_hours ASC", (guild_id,)).fetchall()
            return [dict(r) for r in rows]
        return []

    async def upsert_voice_rank(self, guild_id: int, role_id: int, required_hours: float):
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO voice_ranks (guild_id, role_id, required_hours) VALUES ($1,$2,$3)
                    ON CONFLICT (guild_id, role_id) DO UPDATE SET required_hours = EXCLUDED.required_hours
                    """,
                    guild_id, role_id, required_hours,
                )
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute("INSERT OR REPLACE INTO voice_ranks (guild_id, role_id, required_hours) VALUES (?,?,?)", (guild_id, role_id, required_hours))
                self.sqlite_conn.commit()

    async def remove_voice_rank(self, guild_id: int, role_id: int):
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute("DELETE FROM voice_ranks WHERE guild_id=$1 AND role_id=$2", guild_id, role_id)
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute("DELETE FROM voice_ranks WHERE guild_id=? AND role_id=?", (guild_id, role_id))
                self.sqlite_conn.commit()

    # ---- Role Panels & Saved Embeds ----
    async def save_embed_preset(self, guild_id: int, name: str, payload: dict[str, Any]):
        key = name.strip().lower()
        raw = json.dumps(payload)
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO saved_embeds (guild_id, name, payload_json) VALUES ($1,$2,$3)
                    ON CONFLICT (guild_id, name) DO UPDATE SET payload_json = EXCLUDED.payload_json
                    """,
                    guild_id, key, raw,
                )
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute("INSERT OR REPLACE INTO saved_embeds (guild_id, name, payload_json) VALUES (?,?,?)", (guild_id, key, raw))
                self.sqlite_conn.commit()

    async def get_embed_preset(self, guild_id: int, name: str) -> Optional[dict[str, Any]]:
        key = name.strip().lower()
        raw = None
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT payload_json FROM saved_embeds WHERE guild_id=$1 AND name=$2", guild_id, key)
                raw = row["payload_json"] if row else None
        elif self.sqlite_conn:
            row = self.sqlite_conn.execute("SELECT payload_json FROM saved_embeds WHERE guild_id=? AND name=?", (guild_id, key)).fetchone()
            raw = row["payload_json"] if row else None
        if not raw:
            return None
        try:
            return json.loads(raw)
        except Exception:
            return None

    async def get_role_panel(self, guild_id: int, panel_name: str) -> Optional[dict[str, Any]]:
        key = panel_name.strip().lower()
        row = None
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                r = await conn.fetchrow("SELECT * FROM role_panels WHERE guild_id=$1 AND panel_name=$2", guild_id, key)
                row = dict(r) if r else None
        elif self.sqlite_conn:
            r = self.sqlite_conn.execute("SELECT * FROM role_panels WHERE guild_id=? AND panel_name=?", (guild_id, key)).fetchone()
            row = dict(r) if r else None
        if not row:
            return None
        try:
            row["items"] = json.loads(row.get("items_json") or "[]")
        except Exception:
            row["items"] = []
        return row

    async def list_role_panels(self, guild_id: int) -> list[dict[str, Any]]:
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM role_panels WHERE guild_id=$1 ORDER BY panel_name ASC", guild_id)
                return [dict(r) for r in rows]
        if self.sqlite_conn:
            rows = self.sqlite_conn.execute("SELECT * FROM role_panels WHERE guild_id=? ORDER BY panel_name ASC", (guild_id,)).fetchall()
            return [dict(r) for r in rows]
        return []

    async def upsert_role_panel(
        self,
        guild_id: int,
        panel_name: str,
        title: str,
        description: str,
        color: int,
        single_choice: bool,
        items: list[dict[str, Any]],
        embed_preset: Optional[str] = None,
        channel_id: Optional[int] = None,
        message_id: Optional[int] = None,
    ):
        key = panel_name.strip().lower()
        raw_items = json.dumps(items)
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO role_panels (guild_id, panel_name, title, description, color, single_choice, items_json, embed_preset, channel_id, message_id)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                    ON CONFLICT (guild_id, panel_name) DO UPDATE
                    SET title = EXCLUDED.title,
                        description = EXCLUDED.description,
                        color = EXCLUDED.color,
                        single_choice = EXCLUDED.single_choice,
                        items_json = EXCLUDED.items_json,
                        embed_preset = COALESCE(EXCLUDED.embed_preset, role_panels.embed_preset),
                        channel_id = COALESCE(EXCLUDED.channel_id, role_panels.channel_id),
                        message_id = COALESCE(EXCLUDED.message_id, role_panels.message_id)
                    """,
                    guild_id, key, title, description, color, single_choice, raw_items, embed_preset, channel_id, message_id,
                )
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute(
                    """
                    INSERT INTO role_panels (guild_id, panel_name, title, description, color, single_choice, items_json, embed_preset, channel_id, message_id)
                    VALUES (?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT (guild_id, panel_name) DO UPDATE
                    SET title = excluded.title,
                        description = excluded.description,
                        color = excluded.color,
                        single_choice = excluded.single_choice,
                        items_json = excluded.items_json,
                        embed_preset = COALESCE(excluded.embed_preset, role_panels.embed_preset),
                        channel_id = COALESCE(excluded.channel_id, role_panels.channel_id),
                        message_id = COALESCE(excluded.message_id, role_panels.message_id)
                    """,
                    (guild_id, key, title, description, color, 1 if single_choice else 0, raw_items, embed_preset, channel_id, message_id),
                )
                self.sqlite_conn.commit()

    # ---- Pomodoro Prefs, Tasks, Diaries, ModMail ----
    async def get_pomodoro_mentions_enabled(self, user_id: int) -> bool:
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT mentions_enabled FROM pomodoro_user_prefs WHERE user_id=$1", user_id)
                return bool(row["mentions_enabled"]) if row else True
        if self.sqlite_conn:
            row = self.sqlite_conn.execute("SELECT mentions_enabled FROM pomodoro_user_prefs WHERE user_id=?", (user_id,)).fetchone()
            return bool(row["mentions_enabled"]) if row else True
        return True

    async def set_pomodoro_mentions_enabled(self, user_id: int, enabled: bool):
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO pomodoro_user_prefs (user_id, mentions_enabled) VALUES ($1,$2)
                    ON CONFLICT (user_id) DO UPDATE SET mentions_enabled = EXCLUDED.mentions_enabled
                    """,
                    user_id, enabled,
                )
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute(
                    "INSERT OR REPLACE INTO pomodoro_user_prefs (user_id, mentions_enabled) VALUES (?,?)",
                    (user_id, 1 if enabled else 0),
                )
                self.sqlite_conn.commit()

    async def add_task(self, guild_id: int, user_id: int, title: str, due_text: str = "") -> int:
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow(
                    "INSERT INTO user_tasks (guild_id, user_id, title, due_text, completed) VALUES ($1,$2,$3,$4,FALSE) RETURNING id",
                    guild_id, user_id, title, due_text,
                )
                return int(row["id"])
        if self.sqlite_conn:
            async with self._lock:
                cur = self.sqlite_conn.execute(
                    "INSERT INTO user_tasks (guild_id, user_id, title, due_text, completed) VALUES (?,?,?,?,0)",
                    (guild_id, user_id, title, due_text),
                )
                self.sqlite_conn.commit()
                return int(cur.lastrowid or 0)
        return 0

    async def list_tasks(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM user_tasks WHERE guild_id=$1 AND user_id=$2 ORDER BY id ASC", guild_id, user_id)
                return [dict(r) for r in rows]
        if self.sqlite_conn:
            rows = self.sqlite_conn.execute("SELECT * FROM user_tasks WHERE guild_id=? AND user_id=? ORDER BY id ASC", (guild_id, user_id)).fetchall()
            return [dict(r) for r in rows]
        return []

    async def complete_task(self, guild_id: int, user_id: int, task_id: Optional[int] = None) -> Optional[dict[str, Any]]:
        tasks_list = await self.list_tasks(guild_id, user_id)
        target = None
        if task_id is not None:
            target = next((t for t in tasks_list if int(t["id"]) == task_id and not t["completed"]), None)
        else:
            target = next((t for t in tasks_list if not t["completed"]), None)
        if not target:
            return None
        tid = int(target["id"])
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute("UPDATE user_tasks SET completed=TRUE WHERE id=$1 AND user_id=$2", tid, user_id)
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute("UPDATE user_tasks SET completed=1 WHERE id=? AND user_id=?", (tid, user_id))
                self.sqlite_conn.commit()
        return target

    async def delete_task(self, guild_id: int, user_id: int, task_id: int) -> bool:
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                res = await conn.execute("DELETE FROM user_tasks WHERE guild_id=$1 AND user_id=$2 AND id=$3", guild_id, user_id, task_id)
                return res.endswith("1")
        if self.sqlite_conn:
            async with self._lock:
                cur = self.sqlite_conn.execute("DELETE FROM user_tasks WHERE guild_id=? AND user_id=? AND id=?", (guild_id, user_id, task_id))
                self.sqlite_conn.commit()
                return cur.rowcount > 0
        return False

    async def clear_completed_tasks(self, guild_id: int, user_id: int):
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute("DELETE FROM user_tasks WHERE guild_id=$1 AND user_id=$2 AND completed=TRUE", guild_id, user_id)
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute("DELETE FROM user_tasks WHERE guild_id=? AND user_id=? AND completed=1", (guild_id, user_id))
                self.sqlite_conn.commit()

    async def add_diary_entry(self, guild_id: int, user_id: int, entry_date: str, content: str):
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute("INSERT INTO user_diaries (guild_id, user_id, entry_date, content) VALUES ($1,$2,$3,$4)", guild_id, user_id, entry_date, content)
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute("INSERT INTO user_diaries (guild_id, user_id, entry_date, content) VALUES (?,?,?,?)", (guild_id, user_id, entry_date, content))
                self.sqlite_conn.commit()

    async def count_diary_entries(self, guild_id: int, user_id: int) -> int:
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT COUNT(*) AS c FROM user_diaries WHERE guild_id=$1 AND user_id=$2", guild_id, user_id)
                return int(row["c"]) if row else 0
        if self.sqlite_conn:
            row = self.sqlite_conn.execute("SELECT COUNT(*) AS c FROM user_diaries WHERE guild_id=? AND user_id=?", (guild_id, user_id)).fetchone()
            return int(row["c"]) if row else 0
        return 0

    async def get_open_modmail_by_user(self, guild_id: int, user_id: int) -> Optional[dict[str, Any]]:
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM modmail_tickets WHERE guild_id=$1 AND user_id=$2 AND closed=FALSE ORDER BY id DESC LIMIT 1", guild_id, user_id)
                return dict(row) if row else None
        if self.sqlite_conn:
            row = self.sqlite_conn.execute("SELECT * FROM modmail_tickets WHERE guild_id=? AND user_id=? AND closed=0 ORDER BY id DESC LIMIT 1", (guild_id, user_id)).fetchone()
            return dict(row) if row else None
        return None

    async def get_modmail_by_thread(self, thread_id: int) -> Optional[dict[str, Any]]:
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM modmail_tickets WHERE thread_id=$1", thread_id)
                return dict(row) if row else None
        if self.sqlite_conn:
            row = self.sqlite_conn.execute("SELECT * FROM modmail_tickets WHERE thread_id=?", (thread_id,)).fetchone()
            return dict(row) if row else None
        return None

    async def create_modmail_ticket(self, guild_id: int, user_id: int, thread_id: int):
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute("INSERT INTO modmail_tickets (guild_id, user_id, thread_id, closed) VALUES ($1,$2,$3,FALSE)", guild_id, user_id, thread_id)
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute("INSERT INTO modmail_tickets (guild_id, user_id, thread_id, closed) VALUES (?,?,?,0)", (guild_id, user_id, thread_id))
                self.sqlite_conn.commit()

    async def close_modmail_ticket(self, thread_id: int):
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute("UPDATE modmail_tickets SET closed=TRUE WHERE thread_id=$1", thread_id)
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute("UPDATE modmail_tickets SET closed=1 WHERE thread_id=?", (thread_id,))
                self.sqlite_conn.commit()

    async def get_quest_claimed(self, guild_id: int, user_id: int, quest_id: str, quest_date: str) -> bool:
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT claimed FROM user_quests WHERE guild_id=$1 AND user_id=$2 AND quest_id=$3 AND quest_date=$4", guild_id, user_id, quest_id, quest_date)
                return bool(row["claimed"]) if row else False
        if self.sqlite_conn:
            row = self.sqlite_conn.execute("SELECT claimed FROM user_quests WHERE guild_id=? AND user_id=? AND quest_id=? AND quest_date=?", (guild_id, user_id, quest_id, quest_date)).fetchone()
            return bool(row["claimed"]) if row else False
        return False

    async def set_quest_claimed(self, guild_id: int, user_id: int, quest_id: str, quest_date: str):
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO user_quests (guild_id, user_id, quest_id, quest_date, claimed) VALUES ($1,$2,$3,$4,TRUE)
                    ON CONFLICT (guild_id, user_id, quest_id, quest_date) DO UPDATE SET claimed=TRUE
                    """,
                    guild_id, user_id, quest_id, quest_date,
                )
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute(
                    "INSERT OR REPLACE INTO user_quests (guild_id, user_id, quest_id, quest_date, claimed) VALUES (?,?,?,?,1)",
                    (guild_id, user_id, quest_id, quest_date),
                )
                self.sqlite_conn.commit()

    async def upsert_recap_schedule(self, guild_id: int, recap_type: str, channel_id: int, day_num: int, time_ist: str, ping_role_id: Optional[int], custom_message: str):
        if self.use_postgres and self.pool:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO recap_schedules (guild_id, recap_type, channel_id, day_num, time_ist, ping_role_id, custom_message)
                    VALUES ($1,$2,$3,$4,$5,$6,$7)
                    ON CONFLICT (guild_id, recap_type) DO UPDATE
                    SET channel_id=EXCLUDED.channel_id, day_num=EXCLUDED.day_num, time_ist=EXCLUDED.time_ist,
                        ping_role_id=EXCLUDED.ping_role_id, custom_message=EXCLUDED.custom_message
                    """,
                    guild_id, recap_type, channel_id, day_num, time_ist, ping_role_id, custom_message,
                )
        elif self.sqlite_conn:
            async with self._lock:
                self.sqlite_conn.execute(
                    """
                    INSERT OR REPLACE INTO recap_schedules (guild_id, recap_type, channel_id, day_num, time_ist, ping_role_id, custom_message, last_sent_key)
                    VALUES (?,?,?,?,?,?,?,COALESCE((SELECT last_sent_key FROM recap_schedules WHERE guild_id=? AND recap_type=?), ''))
                    """,
                    (guild_id, recap_type, channel_id, day_num, time_ist, ping_role_id, custom_message, guild_id, recap_type),
                )
                self.sqlite_conn.commit()


db = CloudDatabaseManager(os.environ.get("DATABASE_URL"))


# ---- Role Panel Views (Custom Embed / Preset + Role-Only Buttons) ----
class RolePanelButton(discord.ui.Button):
    def __init__(self, guild_id: int, panel_name: str, role_id: int, label: str, style: discord.ButtonStyle, emoji: Optional[str], single_choice: bool, all_role_ids: list[int]):
        super().__init__(
            label=label[:80],
            style=style,
            emoji=emoji,
            custom_id=f"rpanel:{guild_id}:{panel_name}:{role_id}",
        )
        self.guild_id = guild_id
        self.panel_name = panel_name
        self.role_id = role_id
        self.single_choice = single_choice
        self.all_role_ids = all_role_ids

    async def callback(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message("❌ Server members only.", ephemeral=True)
        member = interaction.user
        target_role = interaction.guild.get_role(self.role_id)
        if not target_role:
            return await interaction.response.send_message("❌ Role no longer exists.", ephemeral=True)
        try:
            if self.single_choice:
                to_remove = [
                    interaction.guild.get_role(rid)
                    for rid in self.all_role_ids
                    if rid != self.role_id and interaction.guild.get_role(rid) in member.roles
                ]
                valid_remove = [r for r in to_remove if r is not None]
                if valid_remove:
                    await member.remove_roles(*valid_remove, reason="RolePanel single-choice")
                if target_role in member.roles:
                    await member.remove_roles(target_role, reason="RolePanel toggle off")
                    msg = f"Removed {target_role.mention}."
                else:
                    await member.add_roles(target_role, reason="RolePanel select")
                    msg = f"Selected {target_role.mention}."
            else:
                if target_role in member.roles:
                    await member.remove_roles(target_role, reason="RolePanel toggle off")
                    msg = f"Removed {target_role.mention}."
                else:
                    await member.add_roles(target_role, reason="RolePanel add")
                    msg = f"Added {target_role.mention}."
            await interaction.response.send_message(msg, ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message("❌ Missing permissions / role hierarchy to edit that role.", ephemeral=True)
        except discord.HTTPException as exc:
            await interaction.response.send_message(f"❌ Discord error: `{exc}`", ephemeral=True)


class RolePanelView(discord.ui.View):
    def __init__(self, guild_id: int, panel_name: str, items: list[dict[str, Any]], single_choice: bool):
        super().__init__(timeout=None)
        all_role_ids = [int(it["role_id"]) for it in items]
        style_map = {
            "primary": discord.ButtonStyle.primary,
            "secondary": discord.ButtonStyle.secondary,
            "success": discord.ButtonStyle.success,
            "danger": discord.ButtonStyle.danger,
        }
        for it in items[:25]:
            style = style_map.get(str(it.get("style", "secondary")).lower(), discord.ButtonStyle.secondary)
            self.add_item(
                RolePanelButton(
                    guild_id=guild_id,
                    panel_name=panel_name,
                    role_id=int(it["role_id"]),
                    label=str(it.get("label") or "Role"),
                    style=style,
                    emoji=it.get("emoji"),
                    single_choice=single_choice,
                    all_role_ids=all_role_ids,
                )
            )


# ---- Leaderboard Explorer View (Owner-Restricted) ----
class LeaderboardExplorerView(discord.ui.View):
    def __init__(self, bot: commands.Bot, guild_id: int, requester_id: int, timeframe: str = "weekly", mode: str = "all", page: int = 0):
        super().__init__(timeout=180)
        self.bot = bot
        self.guild_id = guild_id
        self.requester_id = requester_id
        self.timeframe = timeframe
        self.mode = mode
        self.page = page

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.requester_id:
            await interaction.response.send_message("❌ Only the user who ran `/leaderboard` can use these controls.", ephemeral=True)
            return False
        return True

    async def _refresh(self, interaction: discord.Interaction):
        cog = self.bot.get_cog("VCTracker")
        if not cog or not interaction.guild:
            return
        embed, file_obj = await cog.build_leaderboard_payload(interaction.guild, self.timeframe, self.mode, self.page)
        attachments = [file_obj] if file_obj else []
        await interaction.response.edit_message(embed=embed, attachments=attachments, view=self)

    @discord.ui.button(label="Daily", style=discord.ButtonStyle.secondary)
    async def btn_daily(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.timeframe, self.page = "daily", 0
        await self._refresh(interaction)

    @discord.ui.button(label="Weekly", style=discord.ButtonStyle.primary)
    async def btn_weekly(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.timeframe, self.page = "weekly", 0
        await self._refresh(interaction)

    @discord.ui.button(label="Monthly", style=discord.ButtonStyle.secondary)
    async def btn_monthly(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.timeframe, self.page = "monthly", 0
        await self._refresh(interaction)

    @discord.ui.button(label="All-Time", style=discord.ButtonStyle.secondary)
    async def btn_all(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.timeframe, self.page = "all", 0
        await self._refresh(interaction)

    @discord.ui.button(label="◀", style=discord.ButtonStyle.secondary)
    async def btn_prev(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page = max(0, self.page - 1)
        await self._refresh(interaction)

    @discord.ui.button(label="▶", style=discord.ButtonStyle.secondary)
    async def btn_next(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page += 1
        await self._refresh(interaction)


# ---- Shop View (Populates Options in __init__) ----
class ShopRoleSelect(discord.ui.Select):
    def __init__(self, guild_id: int, shop_items: list[dict[str, Any]]):
        options = []
        for it in shop_items[:25]:
            rid = int(it["role_id"])
            price = int(it["price"])
            days = int(it.get("duration_days") or 0)
            desc = f"{price} coins • " + (f"{days}d rental" if days > 0 else "Permanent")
            options.append(discord.SelectOption(label=f"Role {rid}"[:100], value=str(rid), description=desc[:100]))
        if not options:
            options.append(discord.SelectOption(label="No roles configured", value="none", description="Admin: /shop-add"))
        super().__init__(placeholder="Select a role to buy...", min_values=1, max_values=1, options=options)
        self.guild_id = guild_id

    async def callback(self, interaction: discord.Interaction):
        if self.values[0] == "none":
            return await interaction.response.send_message("No shop items available.", ephemeral=True)
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        role_id = int(self.values[0])
        role = interaction.guild.get_role(role_id)
        if not role:
            return await interaction.response.send_message("❌ Role no longer exists.", ephemeral=True)
        ok, reason, price = await db.purchase_shop_role_atomic(self.guild_id, interaction.user.id, role_id)
        if not ok:
            return await interaction.response.send_message(f"❌ {reason}", ephemeral=True)
        try:
            await interaction.user.add_roles(role, reason="Role Shop purchase")
        except discord.Forbidden:
            await db.add_coins(self.guild_id, interaction.user.id, price)
            return await interaction.response.send_message("❌ Missing role hierarchy to assign role; coins refunded.", ephemeral=True)
        await interaction.response.send_message(f"✅ Purchased {role.mention} for **{price}** coins!", ephemeral=True)


class ShopBrowseView(discord.ui.View):
    def __init__(self, guild_id: int, shop_items: list[dict[str, Any]]):
        super().__init__(timeout=120)
        self.select_role = ShopRoleSelect(guild_id, shop_items)
        self.add_item(self.select_role)


# ---- Pomodoro Live Card View ----
class PomodoroLiveCardView(discord.ui.View):
    def __init__(self, bot: commands.Bot, guild_id: int, channel_id: int):
        super().__init__(timeout=None)
        self.bot = bot
        self.guild_id = guild_id
        self.channel_id = channel_id

    @discord.ui.button(label="Stop", style=discord.ButtonStyle.danger, emoji="⏹️", custom_id="ink_pomo_stop")
    async def stop_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        cog: Optional["PomodoroTasksCog"] = self.bot.get_cog("PomodoroTasks")  # type: ignore
        if not cog:
            return await interaction.response.send_message("❌ Pomodoro cog unavailable.", ephemeral=True)
        stopped_sessions = await cog.stop_room_timer(self.guild_id, self.channel_id)
        if stopped_sessions is None:
            return await interaction.response.send_message("ℹ️ No active Pomodoro timer in this channel.", ephemeral=True)
        await interaction.response.send_message(f"⏹️ Timer stopped after **{stopped_sessions}** session(s).", ephemeral=True)

    @discord.ui.button(label="Refresh", style=discord.ButtonStyle.primary, emoji="🔄", custom_id="ink_pomo_refresh")
    async def refresh_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        cog: Optional["PomodoroTasksCog"] = self.bot.get_cog("PomodoroTasks")  # type: ignore
        if not cog:
            return await interaction.response.send_message("❌ Pomodoro cog unavailable.", ephemeral=True)
        state = cog.active_timers.get((self.guild_id, self.channel_id))
        if not state:
            return await interaction.response.send_message("ℹ️ No active Pomodoro timer in this channel.", ephemeral=True)
        await cog._update_live_card_message(state)
        await interaction.response.send_message("🔄 Refreshed timer card.", ephemeral=True)


class TempVoiceControlView(discord.ui.View):
    """Persistent room controls for TempVoice channels."""

    def __init__(self, bot: commands.Bot):
        super().__init__(timeout=None)
        self.bot = bot

    async def _resolve_room_context(
        self, interaction: discord.Interaction, require_owner: bool = True
    ) -> Optional[tuple[discord.VoiceChannel, dict[str, Any], discord.Member]]:
        if not interaction.guild:
            await interaction.response.send_message("❌ Use this control inside a server.", ephemeral=True)
            return None

        member = (
            interaction.user
            if isinstance(interaction.user, discord.Member)
            else interaction.guild.get_member(interaction.user.id)
        )
        if not member:
            await interaction.response.send_message("❌ Could not resolve your member profile.", ephemeral=True)
            return None

        target_vc: Optional[discord.VoiceChannel] = None
        if isinstance(interaction.channel, discord.VoiceChannel):
            target_vc = interaction.channel
        elif member.voice and isinstance(member.voice.channel, discord.VoiceChannel):
            target_vc = member.voice.channel

        if not target_vc:
            await interaction.response.send_message(
                "❌ Join a TempVoice room first.", ephemeral=True
            )
            return None

        room = await db.get_temp_voice_room(target_vc.id)
        if not room:
            await interaction.response.send_message(
                "❌ This channel is not a registered TempVoice room.", ephemeral=True
            )
            return None

        if require_owner and int(room["owner_id"]) != member.id:
            await interaction.response.send_message(
                f"❌ Only <@{room['owner_id']}> can use this control.", ephemeral=True
            )
            return None

        return target_vc, room, member

    @discord.ui.button(label="Toggle Chat", style=discord.ButtonStyle.primary, emoji="💬", custom_id="ink_tempvoice_toggle_chat")
    async def toggle_chat_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        ctx = await self._resolve_room_context(interaction, require_owner=True)
        if not ctx:
            return
        ch, room, owner = ctx
        new_locked = not bool(room.get("chat_locked"))
        try:
            await db.set_temp_voice_chat_locked(ch.id, new_locked)
            default_ow = ch.overwrites_for(interaction.guild.default_role)  # type: ignore
            default_ow.read_message_history = True
            default_ow.send_messages = False if new_locked else True
            await ch.set_permissions(interaction.guild.default_role, overwrite=default_ow)  # type: ignore
            await interaction.response.send_message(
                f"{'🔒 Locked' if new_locked else '💬 Unlocked'} VC chat for {ch.mention}.",
                ephemeral=True,
            )
        except discord.Forbidden:
            await interaction.response.send_message("❌ Missing permissions to update VC chat.", ephemeral=True)

    @discord.ui.button(label="Lock / Unlock VC", style=discord.ButtonStyle.secondary, emoji="🔒", custom_id="ink_tempvoice_lock_vc")
    async def lock_vc_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        ctx = await self._resolve_room_context(interaction, require_owner=True)
        if not ctx:
            return
        ch, room, owner = ctx
        everyone_ow = ch.overwrites_for(interaction.guild.default_role)  # type: ignore
        target_connect = False if everyone_ow.connect is not False else True
        everyone_ow.connect = target_connect
        try:
            await ch.set_permissions(interaction.guild.default_role, overwrite=everyone_ow)  # type: ignore
            await interaction.response.send_message(
                f"{'🔒 Locked' if not target_connect else '🔓 Unlocked'} {ch.mention}.",
                ephemeral=True,
            )
        except discord.Forbidden:
            await interaction.response.send_message("❌ Missing permissions to lock/unlock VC.", ephemeral=True)


# ---- Cogs ----
class VCTrackerCog(commands.Cog, name="VCTracker"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.active_sessions: dict[tuple[int, int], dict[str, Any]] = {}
        self.flush_vc_sessions.start()

    def cog_unload(self):
        self.flush_vc_sessions.cancel()

    def _detect_mode(self, member: discord.Member) -> str:
        vs = member.voice
        if not vs:
            return "plain"
        cam = bool(vs.self_video)
        ss = bool(vs.self_stream)
        if cam and ss:
            return "cam_ss"
        if cam:
            return "cam"
        if ss:
            return "ss"
        return "plain"

    async def reconcile_checkpoints_on_startup(self):
        checkpoints = await db.get_all_checkpoints()
        now_ts = datetime.datetime.now(UTC).timestamp()
        for cp in checkpoints:
            gid, uid = int(cp["guild_id"]), int(cp["user_id"])
            last_ts = float(cp["last_ts"])
            delta = min(now_ts - last_ts, 900.0)
            if delta > 5:
                await db.add_vc_duration(gid, uid, int(cp["channel_id"]), str(cp["mode"]), last_ts, last_ts + delta)
            await db.delete_checkpoint(gid, uid)

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        if member.bot or not member.guild:
            return
        gid, uid = member.guild.id, member.id
        key = (gid, uid)
        now_ts = datetime.datetime.now(UTC).timestamp()

        if key in self.active_sessions:
            prev = self.active_sessions.pop(key)
            await db.add_vc_duration(gid, uid, prev["channel_id"], prev["mode"], prev["start_ts"], now_ts)
            await db.delete_checkpoint(gid, uid)

        if after.channel and isinstance(after.channel, discord.VoiceChannel):
            mode = self._detect_mode(member)
            self.active_sessions[key] = {"channel_id": after.channel.id, "mode": mode, "start_ts": now_ts}
            await db.upsert_checkpoint(gid, uid, after.channel.id, mode, now_ts)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        key = (member.guild.id, member.id)
        if key in self.active_sessions:
            prev = self.active_sessions.pop(key)
            now_ts = datetime.datetime.now(UTC).timestamp()
            await db.add_vc_duration(member.guild.id, member.id, prev["channel_id"], prev["mode"], prev["start_ts"], now_ts)
            await db.delete_checkpoint(member.guild.id, member.id)
        extras = self.bot.get_cog("CommunityExtras")
        if extras and hasattr(extras, "afk_users"):
            extras.afk_users.pop(member.id, None)

    @tasks.loop(minutes=5)
    async def flush_vc_sessions(self):
        now_ts = datetime.datetime.now(UTC).timestamp()
        for (gid, uid), sess in list(self.active_sessions.items()):
            start_ts = float(sess["start_ts"])
            if now_ts - start_ts >= 60:
                await db.add_vc_duration(gid, uid, sess["channel_id"], sess["mode"], start_ts, now_ts)
                sess["start_ts"] = now_ts
                await db.upsert_checkpoint(gid, uid, sess["channel_id"], sess["mode"], now_ts)
                settings = await db.get_guild_settings(gid)
                hours = (now_ts - start_ts) / 3600.0
                coins = max(1, int(hours * float(settings.get("coins_per_hour", 20))))
                await db.add_coins(gid, uid, coins)

    @flush_vc_sessions.before_loop
    async def before_flush(self):
        await self.bot.wait_until_ready()

    def _period_range(self, timeframe: str) -> tuple[float, float, str]:
        now = now_ist()
        if timeframe == "daily":
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            return start.astimezone(UTC).timestamp(), now.astimezone(UTC).timestamp(), "Today (IST)"
        if timeframe == "monthly":
            start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            return start.astimezone(UTC).timestamp(), now.astimezone(UTC).timestamp(), "This Month (IST)"
        if timeframe == "all":
            return 0.0, now.astimezone(UTC).timestamp(), "All-Time"
        start = (now - datetime.timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        return start.astimezone(UTC).timestamp(), now.astimezone(UTC).timestamp(), "This Week (IST)"

    async def build_leaderboard_payload(self, guild: discord.Guild, timeframe: str, mode: str, page: int) -> tuple[discord.Embed, Optional[discord.File]]:
        start_ts, end_ts, label = self._period_range(timeframe)
        totals = await db.get_vc_totals_in_range(guild.id, start_ts, end_ts, mode=mode)
        sorted_rows = sorted(totals.items(), key=lambda x: x[1], reverse=True)
        entries: list[dict[str, Any]] = []
        for uid, sec in sorted_rows[:10]:
            member = guild.get_member(uid)
            name = member.display_name if member else f"User {uid}"
            entries.append({"user_id": uid, "name": name, "seconds": sec})

        page_size = 10
        chunk = sorted_rows[page * page_size : (page + 1) * page_size]
        lines = []
        for idx, (uid, sec) in enumerate(chunk, start=page * page_size + 1):
            lines.append(f"`#{idx}` <@{uid}> — **{fmt_duration(sec)}**")

        embed = discord.Embed(
            title=f"🏆 {guild.name} — Leaderboard",
            description="\n".join(lines) if lines else "No tracked VC sessions yet.",
            color=0x7048C4,
        )
        embed.set_footer(text=f"{label} • Mode: {mode.upper()} • Page {page + 1}")

        png_bytes = render_leaderboard_card_png(
            title=f"{guild.name} TOP 10",
            subtitle=f"{label} • Filter: {mode.upper()}",
            entries=entries,
        )
        file_obj = discord.File(io.BytesIO(png_bytes), filename="leaderboard.png") if png_bytes else None
        if file_obj:
            embed.set_image(url="attachment://leaderboard.png")
        return embed, file_obj

    @app_commands.command(name="leaderboard", description="View the server VC study leaderboard card")
    @app_commands.guild_only()
    async def leaderboard_cmd(self, interaction: discord.Interaction, timeframe: str = "weekly", mode: str = "all"):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        embed, file_obj = await self.build_leaderboard_payload(interaction.guild, timeframe, mode, 0)
        view = LeaderboardExplorerView(self.bot, interaction.guild.id, interaction.user.id, timeframe=timeframe, mode=mode, page=0)
        if file_obj:
            await interaction.response.send_message(embed=embed, file=file_obj, view=view)
        else:
            await interaction.response.send_message(embed=embed, view=view)

    @app_commands.command(name="stats", description="View VC study stats for yourself or a member")
    @app_commands.guild_only()
    async def stats_cmd(self, interaction: discord.Interaction, member: Optional[discord.Member] = None):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        target = member or (interaction.user if isinstance(interaction.user, discord.Member) else None)
        if not target:
            return
        stats = await db.get_user_vc_stats(interaction.guild.id, target.id)
        embed = discord.Embed(title=f"⏱️ Study Stats — {target.display_name}", color=0x5865F2)
        embed.add_field(name="Total", value=fmt_duration(stats["total_seconds"]))
        embed.add_field(name="Plain VC", value=fmt_duration(stats["plain_seconds"]))
        embed.add_field(name="Cam Only", value=fmt_duration(stats["cam_seconds"]))
        embed.add_field(name="Screen Share", value=fmt_duration(stats["ss_seconds"]))
        embed.add_field(name="Cam + SS", value=fmt_duration(stats["cam_ss_seconds"]))
        await interaction.response.send_message(embed=embed)


class VoiceRanksCog(commands.Cog, name="VoiceRanks"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="ranks", description="View or configure Voice Rank tiers")
    @app_commands.guild_only()
    async def ranks_cmd(self, interaction: discord.Interaction, action: str = "view", role: Optional[discord.Role] = None, required_hours: float = 10.0):
        if not interaction.guild:
            return
        gid = interaction.guild.id
        if action == "add" and role:
            if not interaction.user.guild_permissions.manage_guild:  # type: ignore
                return await interaction.response.send_message("❌ Manage Server required.", ephemeral=True)
            await db.upsert_voice_rank(gid, role.id, required_hours)
            return await interaction.response.send_message(f"✅ Added {role.mention} at **{required_hours}h**.", ephemeral=True)
        if action == "remove" and role:
            if not interaction.user.guild_permissions.manage_guild:  # type: ignore
                return await interaction.response.send_message("❌ Manage Server required.", ephemeral=True)
            await db.remove_voice_rank(gid, role.id)
            return await interaction.response.send_message(f"✅ Removed {role.mention} from Voice Ranks.", ephemeral=True)
        ranks = await db.get_voice_ranks(gid)
        desc = "\n".join(f"• <@&{r['role_id']}> — **{r['required_hours']}h**" for r in ranks) or "No voice ranks configured."
        await interaction.response.send_message(embed=discord.Embed(title="🎖️ Voice Ranks", description=desc, color=0x5865F2))


class EconomyShopCog(commands.Cog, name="EconomyShop"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.rental_sweep.start()

    def cog_unload(self):
        self.rental_sweep.cancel()

    async def sweep_expired_rentals(self):
        now_ts = datetime.datetime.now(UTC).timestamp()
        expired = await db.get_expired_rentals(now_ts)
        for r in expired:
            guild = self.bot.get_guild(int(r["guild_id"]))
            member = guild.get_member(int(r["user_id"])) if guild else None
            role = guild.get_role(int(r["role_id"])) if guild else None
            if member and role:
                try:
                    await member.remove_roles(role, reason="Expired role rental")
                except discord.HTTPException:
                    pass
            await db.delete_rental(int(r["guild_id"]), int(r["user_id"]), int(r["role_id"]))

    @tasks.loop(minutes=15)
    async def rental_sweep(self):
        await self.sweep_expired_rentals()

    @rental_sweep.before_loop
    async def before_sweep(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="balance", description="Check coin balance")
    @app_commands.guild_only()
    async def balance_cmd(self, interaction: discord.Interaction, member: Optional[discord.Member] = None):
        if not interaction.guild:
            return
        target = member or (interaction.user if isinstance(interaction.user, discord.Member) else None)
        if not target:
            return
        wallet = await db.get_wallet(interaction.guild.id, target.id)
        await interaction.response.send_message(f"🪙 **{target.display_name}** has **{wallet['coins']}** coins.")

    @app_commands.command(name="daily", description="Claim daily coins (resets 00:00 IST)")
    @app_commands.guild_only()
    async def daily_cmd(self, interaction: discord.Interaction):
        if not interaction.guild:
            return
        ok, total = await db.claim_daily_coins_atomic(interaction.guild.id, interaction.user.id, today_ist_str(), 50)
        if not ok:
            return await interaction.response.send_message(f"⏳ Already claimed today. Balance: **{total}** coins.", ephemeral=True)
        await interaction.response.send_message(f"✅ Claimed **+50** coins! Balance: **{total}** coins.")

    @app_commands.command(name="pay", description="Send coins to another member")
    @app_commands.guild_only()
    async def pay_cmd(self, interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 1, 1000000]):
        if not interaction.guild or member.bot or member.id == interaction.user.id:
            return await interaction.response.send_message("❌ Invalid recipient.", ephemeral=True)
        ok, reason = await db.transfer_coins_atomic(interaction.guild.id, interaction.user.id, member.id, int(amount))
        if not ok:
            return await interaction.response.send_message(f"❌ {reason}", ephemeral=True)
        await interaction.response.send_message(f"💸 Sent **{amount}** coins to {member.mention}.")

    @app_commands.command(name="shop", description="Browse the Role Shop")
    @app_commands.guild_only()
    async def shop_cmd(self, interaction: discord.Interaction):
        if not interaction.guild:
            return
        items = await db.get_shop_roles(interaction.guild.id)
        lines = [f"• <@&{it['role_id']}> — **{it['price']}** coins" for it in items] or ["Shop is empty."]
        embed = discord.Embed(title="🛒 Role Shop", description="\n".join(lines), color=0x2ECC71)
        await interaction.response.send_message(embed=embed, view=ShopBrowseView(interaction.guild.id, items))

    @app_commands.command(name="shop-add", description="Admin: Add a role to the shop")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_guild=True)
    async def shop_add_cmd(self, interaction: discord.Interaction, role: discord.Role, price: int, duration_days: int = 0, description: str = ""):
        if not interaction.guild:
            return
        await db.upsert_shop_role(interaction.guild.id, role.id, price, duration_days, description)
        await interaction.response.send_message(f"✅ Added {role.mention} to shop for **{price}** coins.", ephemeral=True)


class StreaksCog(commands.Cog, name="Streaks"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="streak", description="View study streak & freeze count")
    @app_commands.guild_only()
    async def streak_cmd(self, interaction: discord.Interaction, member: Optional[discord.Member] = None):
        if not interaction.guild:
            return
        target = member or (interaction.user if isinstance(interaction.user, discord.Member) else None)
        if not target:
            return
        st = await db.get_streak(interaction.guild.id, target.id)
        await interaction.response.send_message(
            f"🔥 **{target.display_name}** — Streak: **{st['current_streak']}d** (Best: **{st['longest_streak']}d**, Freezes: **{st['freeze_count']}**)"
        )


class TempVoiceCog(commands.Cog, name="TempVoice"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cleanup_empty_temp_vcs_on_startup(self):
        for r in await db.get_all_temp_voice_rooms():
            guild = self.bot.get_guild(int(r["guild_id"]))
            ch = guild.get_channel(int(r["channel_id"])) if guild else None
            if not ch or not isinstance(ch, discord.VoiceChannel):
                await db.delete_temp_voice_room(int(r["channel_id"]))
                continue
            if len([m for m in ch.members if not m.bot]) == 0:
                await db.delete_temp_voice_room(ch.id)
                try:
                    await ch.delete(reason="Empty TempVoice cleanup")
                except discord.HTTPException:
                    pass

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        if member.bot or not member.guild:
            return
        settings = await db.get_guild_settings(member.guild.id)
        if after.channel and settings.get("tempvoice_creator_id") and after.channel.id == int(settings["tempvoice_creator_id"]):
            category = member.guild.get_channel(int(settings["tempvoice_category_id"])) if settings.get("tempvoice_category_id") else after.channel.category
            name = (settings.get("tempvoice_name_template") or "{user}'s Room").replace("{user}", member.display_name)[:100]
            try:
                new_vc = await member.guild.create_voice_channel(
                    name=name,
                    category=category if isinstance(category, discord.CategoryChannel) else None,
                    user_limit=int(settings.get("tempvoice_default_limit", 0)),
                )
                await member.move_to(new_vc)
                await db.register_temp_voice_room(new_vc.id, member.guild.id, member.id)
            except discord.HTTPException:
                pass
        if before.channel and isinstance(before.channel, discord.VoiceChannel):
            room = await db.get_temp_voice_room(before.channel.id)
            if room and len([m for m in before.channel.members if not m.bot]) == 0:
                await db.delete_temp_voice_room(before.channel.id)
                try:
                    await before.channel.delete(reason="Empty TempVoice")
                except discord.HTTPException:
                    pass

    @app_commands.command(name="tempvoice-setup", description="Admin: Configure Join-to-Create hub")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_guild=True)
    async def tempvoice_setup_cmd(self, interaction: discord.Interaction, hub_channel: discord.VoiceChannel, category: Optional[discord.CategoryChannel] = None):
        if not interaction.guild:
            return
        await db.update_guild_setting(interaction.guild.id, "tempvoice_creator_id", hub_channel.id)
        await db.update_guild_setting(interaction.guild.id, "tempvoice_category_id", category.id if category else None)
        await interaction.response.send_message(f"✅ TempVoice hub set to {hub_channel.mention}.", ephemeral=True)


class PomodoroTasksCog(commands.Cog, name="PomodoroTasks"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.active_timers: dict[tuple[int, int], dict[str, Any]] = {}
        self.tick_loop.start()

    def cog_unload(self):
        self.tick_loop.cancel()

    def _get_vc_member_names(self, channel: Any) -> list[str]:
        if isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
            return [m.display_name for m in channel.members if not m.bot]
        return []

    def _build_phase_embed(self, state: dict[str, Any], remaining_seconds: int, has_image: bool) -> discord.Embed:
        is_focus = state["phase"] == "FOCUS"
        embed = discord.Embed(
            title=f"{'🍅 FOCUS' if is_focus else '☕ BREAK'} — Session {state['session_num']}",
            description=f"Time left: **`{fmt_mm_ss(remaining_seconds)}`**",
            color=0xEB5757 if is_focus else 0x2ECC71,
        )
        if has_image:
            embed.set_image(url="attachment://pomodoro_live.png")
        return embed

    async def _update_live_card_message(self, state: dict[str, Any]):
        channel = state.get("channel")
        msg_id = state.get("live_message_id")
        if not channel or not msg_id:
            return
        now_ts = datetime.datetime.now(UTC).timestamp()
        rem = max(0, int(round(state["phase_end_ts"] - now_ts)))
        member_names = self._get_vc_member_names(channel)
        png_bytes = render_pomodoro_card_png(
            channel_name=getattr(channel, "name", "room"),
            phase=state["phase"],
            session_num=state["session_num"],
            cycles=state["cycles"],
            remaining_seconds=rem,
            focus_minutes=state["focus_minutes"],
            break_minutes=state["break_minutes"],
            member_names=member_names,
        )
        view = PomodoroLiveCardView(self.bot, state["guild_id"], channel.id)
        try:
            msg = await channel.fetch_message(msg_id)
            if png_bytes:
                embed = self._build_phase_embed(state, rem, has_image=True)
                f = discord.File(io.BytesIO(png_bytes), filename="pomodoro_live.png")
                try:
                    await msg.edit(embed=embed, attachments=[f], view=view)
                    return
                except discord.HTTPException:
                    pass
            embed = self._build_phase_embed(state, rem, has_image=False)
            await msg.edit(embed=embed, attachments=[], view=view)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass

    async def stop_room_timer(self, guild_id: int, channel_id: int) -> Optional[int]:
        state = self.active_timers.pop((guild_id, channel_id), None)
        if not state:
            return None
        return int(state.get("session_num", 1))

    @tasks.loop(seconds=60)
    async def tick_loop(self):
        now_ts = datetime.datetime.now(UTC).timestamp()
        for key, state in list(self.active_timers.items()):
            if now_ts >= state["phase_end_ts"]:
                if state["phase"] == "FOCUS":
                    state["phase"] = "BREAK"
                    state["phase_end_ts"] = now_ts + state["break_minutes"] * 60
                else:
                    state["phase"] = "FOCUS"
                    state["session_num"] += 1
                    state["phase_end_ts"] = now_ts + state["focus_minutes"] * 60
            await self._update_live_card_message(state)

    @tick_loop.before_loop
    async def before_tick(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="pomodoro", description="Start, stop, or configure a live Pomodoro timer")
    @app_commands.guild_only()
    async def pomodoro_cmd(self, interaction: discord.Interaction, action: str = "start", focus_minutes: int = 25, break_minutes: int = 5, cycles: int = 4):
        if not interaction.guild or not interaction.channel:
            return
        key = (interaction.guild.id, interaction.channel.id)
        if action == "stop":
            sessions = await self.stop_room_timer(*key)
            if sessions is None:
                return await interaction.response.send_message("ℹ️ No active timer here.", ephemeral=True)
            return await interaction.response.send_message(f"⏹️ Stopped after **{sessions}** session(s).")
        if action == "settings":
            enabled = await db.get_pomodoro_mentions_enabled(interaction.user.id)
            await db.set_pomodoro_mentions_enabled(interaction.user.id, not enabled)
            return await interaction.response.send_message(f"🔔 Timer mentions set to **{'ON' if not enabled else 'OFF'}**.", ephemeral=True)

        now_ts = datetime.datetime.now(UTC).timestamp()
        state = {
            "guild_id": interaction.guild.id,
            "channel": interaction.channel,
            "phase": "FOCUS",
            "session_num": 1,
            "cycles": cycles,
            "focus_minutes": focus_minutes,
            "break_minutes": break_minutes,
            "phase_end_ts": now_ts + focus_minutes * 60,
            "live_message_id": None,
        }
        png_bytes = render_pomodoro_card_png(
            channel_name=getattr(interaction.channel, "name", "room"),
            phase="FOCUS",
            session_num=1,
            cycles=cycles,
            remaining_seconds=focus_minutes * 60,
            focus_minutes=focus_minutes,
            break_minutes=break_minutes,
            member_names=self._get_vc_member_names(interaction.channel),
        )
        view = PomodoroLiveCardView(self.bot, interaction.guild.id, interaction.channel.id)
        embed = self._build_phase_embed(state, focus_minutes * 60, has_image=bool(png_bytes))
        if png_bytes:
            file_obj = discord.File(io.BytesIO(png_bytes), filename="pomodoro_live.png")
            await interaction.response.send_message(embed=embed, file=file_obj, view=view)
        else:
            await interaction.response.send_message(embed=embed, view=view)
        msg = await interaction.original_response()
        state["live_message_id"] = msg.id
        self.active_timers[key] = state

    @app_commands.command(name="task", description="Manage personal study tasks")
    @app_commands.guild_only()
    async def task_cmd(self, interaction: discord.Interaction, action: str = "list", title: str = "", task_id: Optional[int] = None):
        if not interaction.guild:
            return
        gid, uid = interaction.guild.id, interaction.user.id
        if action == "add" and title.strip():
            tid = await db.add_task(gid, uid, title.strip())
            return await interaction.response.send_message(f"✅ Added task `#{tid}`: {title.strip()}", ephemeral=True)
        if action == "complete":
            done = await db.complete_task(gid, uid, task_id)
            return await interaction.response.send_message(f"✅ Completed `#{done['id']}`!" if done else "❌ Task not found.", ephemeral=True)
        if action == "delete" and task_id:
            ok = await db.delete_task(gid, uid, task_id)
            return await interaction.response.send_message("🗑️ Deleted." if ok else "❌ Not found.", ephemeral=True)
        if action == "clear":
            await db.clear_completed_tasks(gid, uid)
            return await interaction.response.send_message("🧹 Cleared completed tasks.", ephemeral=True)
        rows = await db.list_tasks(gid, uid)
        lines = [f"{'✅' if r['completed'] else '⬜'} `#{r['id']}` {r['title']}" for r in rows] or ["No tasks yet."]
        await interaction.response.send_message("\n".join(lines), ephemeral=True)


class ServerBuilderCog(commands.Cog, name="ServerBuilder"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="rolepanel", description="Admin: Create or post custom-embed role panels")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_guild=True)
    async def rolepanel_cmd(
        self,
        interaction: discord.Interaction,
        action: str,
        panel_name: str,
        title: str = "Roles",
        description: str = "Click a button below to toggle a role.",
        embed_preset: Optional[str] = None,
        single_choice: bool = False,
        role: Optional[discord.Role] = None,
        label: Optional[str] = None,
        emoji: Optional[str] = None,
        color: str = "secondary",
        channel: Optional[discord.TextChannel] = None,
    ):
        if not interaction.guild:
            return
        gid = interaction.guild.id
        key = panel_name.strip().lower()
        existing = await db.get_role_panel(gid, key)
        items = list(existing["items"]) if existing else []

        if action == "create":
            await db.upsert_role_panel(
                gid, key, title, description, 0x5865F2, single_choice, items,
                embed_preset=embed_preset.strip().lower() if embed_preset else None,
            )
            return await interaction.response.send_message(f"✅ Saved panel `{key}`.", ephemeral=True)

        if action == "add-role" and role:
            items = [it for it in items if int(it["role_id"]) != role.id]
            items.append({"role_id": role.id, "label": label or role.name, "emoji": emoji, "style": color})
            await db.upsert_role_panel(
                gid, key,
                existing["title"] if existing else title,
                existing["description"] if existing else description,
                int(existing["color"]) if existing else 0x5865F2,
                bool(existing["single_choice"]) if existing else single_choice,
                items,
                embed_preset=existing.get("embed_preset") if existing else embed_preset,
            )
            return await interaction.response.send_message(f"✅ Added {role.mention} to `{key}`.", ephemeral=True)

        if action == "post":
            panel = await db.get_role_panel(gid, key)
            if not panel:
                return await interaction.response.send_message("❌ Panel not found.", ephemeral=True)
            target_ch = channel or (interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None)
            if not target_ch:
                return await interaction.response.send_message("❌ Specify a channel.", ephemeral=True)

            preset_data = await db.get_embed_preset(gid, panel["embed_preset"]) if panel.get("embed_preset") else None
            if preset_data:
                embed = discord.Embed(
                    title=preset_data.get("title") or panel["title"],
                    description=preset_data.get("description") or panel["description"],
                    color=parse_hex_color(preset_data.get("color")),
                )
                if preset_data.get("image"):
                    embed.set_image(url=preset_data["image"])
            else:
                embed = discord.Embed(title=panel["title"], description=panel["description"], color=int(panel.get("color") or 0x5865F2))

            view = RolePanelView(gid, key, panel["items"], bool(panel.get("single_choice")))
            msg = await target_ch.send(embed=embed, view=view)
            await db.upsert_role_panel(gid, key, panel["title"], panel["description"], int(panel.get("color") or 0x5865F2), bool(panel.get("single_choice")), panel["items"], panel.get("embed_preset"), target_ch.id, msg.id)
            return await interaction.response.send_message(f"✅ Posted `{key}` in {target_ch.mention}.", ephemeral=True)

        panels = await db.list_role_panels(gid)
        await interaction.response.send_message("Panels: " + (", ".join(f"`{p['panel_name']}`" for p in panels) or "None"), ephemeral=True)


class ModMailCog(commands.Cog, name="ModMail"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _find_modmail_guilds_for_user(self, user_id: int) -> list[tuple[discord.Guild, discord.ForumChannel]]:
        matches: list[tuple[discord.Guild, discord.ForumChannel]] = []
        for g in self.bot.guilds:
            if not g.get_member(user_id):
                continue
            settings = await db.get_guild_settings(g.id)
            fid = settings.get("modmail_forum_id")
            if fid:
                ch = g.get_channel(int(fid))
                if isinstance(ch, discord.ForumChannel):
                    matches.append((g, ch))
        return matches

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return
        if message.guild is None:
            matches = await self._find_modmail_guilds_for_user(message.author.id)
            if not matches:
                return
            if len(matches) > 1:
                options_txt = "\n".join(f"• **{g.name}** (`{g.id}`)" for g, _ in matches)
                await message.channel.send(f"You share ModMail with multiple servers:\n{options_txt}\nPlease reply with the server ID first.")
                return
            guild, forum = matches[0]
            ticket = await db.get_open_modmail_by_user(guild.id, message.author.id)
            if not ticket:
                created = await forum.create_thread(name=f"ticket-{message.author.name}"[:100], content=f"New ModMail from {message.author.mention} (`{message.author.id}`):\n{message.content}")
                await db.create_modmail_ticket(guild.id, message.author.id, created.thread.id)
            else:
                th = guild.get_thread(int(ticket["thread_id"]))
                if isinstance(th, discord.Thread):
                    await th.send(f"**{message.author}:** {message.content}")
            return

        if isinstance(message.channel, discord.Thread):
            ticket = await db.get_modmail_by_thread(message.channel.id)
            if ticket and not ticket.get("closed"):
                if message.content.startswith("//"):
                    return
                guild = self.bot.get_guild(int(ticket["guild_id"]))
                user = guild.get_member(int(ticket["user_id"])) if guild else None
                if user:
                    try:
                        await user.send(f"**{guild.name if guild else 'Staff'}:** {message.content}")
                    except discord.Forbidden:
                        pass


class CommunityExtrasCog(commands.Cog, name="CommunityExtras"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.afk_users: dict[int, str] = {}

    @app_commands.command(name="quests", description="View and claim daily study quests")
    @app_commands.guild_only()
    async def quests_cmd(self, interaction: discord.Interaction):
        if not interaction.guild:
            return
        qd = today_ist_str()
        lines = []
        for q in QUEST_DEFINITIONS:
            claimed = await db.get_quest_claimed(interaction.guild.id, interaction.user.id, q["id"], qd)
            lines.append(f"{'✅' if claimed else '⬜'} {q['title']} (+{q['reward']} coins)")
        await interaction.response.send_message("\n".join(lines), ephemeral=True)


class StudyCompanionBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents)
        self._startup_done = False

    async def setup_hook(self):
        await db.connect()
        self.add_view(TempVoiceControlView(self))
        self.add_view(PomodoroLiveCardView(self, 0, 0))

        await self.add_cog(VCTrackerCog(self))
        await self.add_cog(VoiceRanksCog(self))
        await self.add_cog(EconomyShopCog(self))
        await self.add_cog(StreaksCog(self))
        await self.add_cog(TempVoiceCog(self))
        await self.add_cog(PomodoroTasksCog(self))
        await self.add_cog(ServerBuilderCog(self))
        await self.add_cog(ModMailCog(self))
        await self.add_cog(CommunityExtrasCog(self))

        try:
            from dashboard_api import start_dashboard_api
            await start_dashboard_api(self, db=db, quest_definitions=QUEST_DEFINITIONS)
        except ImportError:
            print("[Dashboard API] Module not present; skipping.")
        except Exception as exc:
            print(f"[Dashboard API] Failed to start: {exc}")

        await self.tree.sync()
        print("[Slash Commands] Synced globally.")

    async def on_ready(self):
        if not self._startup_done:
            self._startup_done = True
            vc_cog = self.get_cog("VCTracker")
            if isinstance(vc_cog, VCTrackerCog):
                await vc_cog.reconcile_checkpoints_on_startup()
            tv_cog = self.get_cog("TempVoice")
            if isinstance(tv_cog, TempVoiceCog):
                await tv_cog.cleanup_empty_temp_vcs_on_startup()
            eco_cog = self.get_cog("EconomyShop")
            if isinstance(eco_cog, EconomyShopCog):
                await eco_cog.sweep_expired_rentals()
        print(f"Logged in as {self.user} — Status: Online & Ready!")


async def main():
    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        print("[Error] DISCORD_TOKEN environment variable is missing.")
        sys.exit(1)
    bot = StudyCompanionBot()
    try:
        await bot.start(token)
    finally:
        await db.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
