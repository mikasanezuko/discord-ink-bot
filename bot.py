"""
Complete Self-Contained Study, Focus, Economy, Moderation & Server Utility Discord Bot.

Includes:
- Dual-backend persistence (Cloud PostgreSQL via asyncpg with automatic SQLite fallback)
- Keep-alive HTTP server + background sweep tasks
- Voice Channel study tracker (Plain VC, Cam, Screen Share, Cam+SS) with IST date/week/month/custom queries
- Voice Ranks ladder with automatic role assignment (only updates roles when rank tier changes)
- Study-to-earn coin economy, custom economy bonus rules (/bonus-rule), /daily, /pay, /shop, /buy, /buy-freeze
- IST Daily Streaks with automatic Streak Freeze protection
- TempVoice dynamic rooms with built-in VC chat/history permissions, persistent control panel,
  and zero-conflict integration with VC study tracking
- Simultaneous Multi-VC Room Pomodoro timers (/pomodoro: start, stop, settings) with default VC pings ON,
  per-user opt-out toggle, no accountability toggle, and auto-cleanup on stop/empty VC
- Interactive personal Task Board (/task)
- Focus Diaries with evening check-ins (/diary)
- Form-based Announcements (/announce) with role/@everyone ping outside the embed
- Mimu & Discohook-style Embed Studio & Ephemeral Info-Hub Buttons (/embed)
- Self-assign Role Panels (/rolepanel) & Manually Configured Distraction-Blocker Focus Roles (/focus-setup, /focus)
- DM-to-Forum ModMail Help Desk (/modmail-setup) with // internal staff notes and one-click archive/close
- Custom-scheduled Weekly & Monthly IST Automated Recaps (/recap-setup)
- Unified /profile, Daily & Weekly /quests, Live /studying board, Co-op /buddy pairs, /challenge-stats,
  /auditlog-setup, /tracker-adjust, /afk, and interactive /help
"""

import asyncio
import datetime
import http.server
import json
import math
import os
import re
import socketserver
import sqlite3
import threading
from typing import Optional
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands, tasks

try:
    import asyncpg
except ImportError:  # pragma: no cover
    asyncpg = None


# ==============================================================================
# SECTION 1: TIMEZONE, FORMATTING & PARSING UTILITIES
# ==============================================================================

IST = ZoneInfo("Asia/Kolkata")
UTC = datetime.timezone.utc


def get_ist_now() -> datetime.datetime:
    return datetime.datetime.now(IST)


def get_ist_date_str(dt: Optional[datetime.datetime] = None) -> str:
    target = dt.astimezone(IST) if dt else get_ist_now()
    return target.strftime("%Y-%m-%d")


def get_ist_week_str(dt: Optional[datetime.datetime] = None) -> str:
    target = dt.astimezone(IST) if dt else get_ist_now()
    iso_year, iso_week, _ = target.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def get_ist_month_str(dt: Optional[datetime.datetime] = None) -> str:
    target = dt.astimezone(IST) if dt else get_ist_now()
    return target.strftime("%Y-%m")


def format_seconds(total_seconds: int) -> str:
    secs = max(0, int(total_seconds))
    hours, rem = divmod(secs, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes}m {seconds}s"
    if minutes > 0:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


def format_hours_decimal(total_seconds: int) -> str:
    return f"{max(0, int(total_seconds)) / 3600.0:.2f}h"


def build_progress_bar(current: float, target: float, length: int = 12) -> str:
    if target <= 0:
        return "█" * length
    ratio = max(0.0, min(1.0, current / target))
    filled = int(round(ratio * length))
    return "█" * filled + "░" * (length - filled)


def parse_hex_color(raw: Optional[str], default: int = 0x5865F2) -> int:
    if not raw:
        return default
    cleaned = raw.strip().lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{6}", cleaned):
        return int(cleaned, 16)
    return default


def resolve_custom_ist_period(raw_query: Optional[str]) -> dict:
    """
    Resolve natural or structured IST date/week/month/range expressions into
    UTC start/end timestamps plus a clean human-readable IST label.
    """
    now_ist = get_ist_now()
    q = (raw_query or "today").strip().lower()

    if q in {"", "today", "td"}:
        start_ist = now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
        end_ist = start_ist + datetime.timedelta(days=1)
        label = f"Today ({start_ist.strftime('%Y-%m-%d')} IST)"
    elif q in {"yesterday", "yd"}:
        end_ist = now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
        start_ist = end_ist - datetime.timedelta(days=1)
        label = f"Yesterday ({start_ist.strftime('%Y-%m-%d')} IST)"
    elif q in {"this week", "week", "wk"}:
        monday = (now_ist - datetime.timedelta(days=now_ist.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        start_ist = monday
        end_ist = monday + datetime.timedelta(days=7)
        label = (
            f"This Week ({start_ist.strftime('%Y-%m-%d')} to "
            f"{(end_ist - datetime.timedelta(days=1)).strftime('%Y-%m-%d')} IST)"
        )
    elif q in {"last week", "prev week"}:
        this_mon = (now_ist - datetime.timedelta(days=now_ist.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        start_ist = this_mon - datetime.timedelta(days=7)
        end_ist = this_mon
        label = (
            f"Last Week ({start_ist.strftime('%Y-%m-%d')} to "
            f"{(end_ist - datetime.timedelta(days=1)).strftime('%Y-%m-%d')} IST)"
        )
    elif q in {"this month", "month", "mo"}:
        start_ist = now_ist.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if start_ist.month == 12:
            end_ist = start_ist.replace(year=start_ist.year + 1, month=1)
        else:
            end_ist = start_ist.replace(month=start_ist.month + 1)
        label = f"This Month ({start_ist.strftime('%Y-%m')} IST)"
    elif q in {"last month", "prev month"}:
        this_first = now_ist.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if this_first.month == 1:
            start_ist = this_first.replace(year=this_first.year - 1, month=12)
        else:
            start_ist = this_first.replace(month=this_first.month - 1)
        end_ist = this_first
        label = f"Last Month ({start_ist.strftime('%Y-%m')} IST)"
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", q):
        dt = datetime.datetime.strptime(q, "%Y-%m-%d").replace(tzinfo=IST)
        start_ist = dt
        end_ist = dt + datetime.timedelta(days=1)
        label = f"Day ({q} IST)"
    elif re.fullmatch(r"\d{4}-w\d{1,2}", q):
        yr_str, wk_str = q.split("-w")
        yr, wk = int(yr_str), int(wk_str)
        mon = datetime.datetime.fromisocalendar(yr, wk, 1).replace(tzinfo=IST)
        start_ist = mon
        end_ist = mon + datetime.timedelta(days=7)
        label = (
            f"Week {yr}-W{wk:02d} ({start_ist.strftime('%Y-%m-%d')} to "
            f"{(end_ist - datetime.timedelta(days=1)).strftime('%Y-%m-%d')} IST)"
        )
    elif re.fullmatch(r"\d{4}-\d{2}", q):
        yr_str, mo_str = q.split("-")
        yr, mo = int(yr_str), int(mo_str)
        start_ist = datetime.datetime(yr, mo, 1, tzinfo=IST)
        if mo == 12:
            end_ist = datetime.datetime(yr + 1, 1, 1, tzinfo=IST)
        else:
            end_ist = datetime.datetime(yr, mo + 1, 1, tzinfo=IST)
        label = f"Month ({yr:04d}-{mo:02d} IST)"
    elif " to " in q:
        parts = [p.strip() for p in q.split(" to ", 1)]
        d1 = datetime.datetime.strptime(parts[0], "%Y-%m-%d").replace(tzinfo=IST)
        d2 = datetime.datetime.strptime(parts[1], "%Y-%m-%d").replace(tzinfo=IST)
        if d2 < d1:
            d1, d2 = d2, d1
        start_ist = d1
        end_ist = d2 + datetime.timedelta(days=1)
        label = f"Range ({d1.strftime('%Y-%m-%d')} to {d2.strftime('%Y-%m-%d')} IST)"
    else:
        raise ValueError(
            "Unsupported period format. Try `today`, `yesterday`, `this week`, `last week`, "
            "`this month`, `last month`, `YYYY-MM-DD`, `YYYY-W##`, `YYYY-MM`, or `YYYY-MM-DD to YYYY-MM-DD`."
        )

    return {
        "key": q,
        "label": label,
        "start_utc": start_ist.astimezone(UTC),
        "end_utc": end_ist.astimezone(UTC),
    }


# ==============================================================================
# SECTION 2: DUAL-BACKEND DATABASE LAYER (POSTGRESQL + SQLITE FALLBACK)
# ==============================================================================

class CloudDatabaseManager:
    def __init__(self, database_url: Optional[str] = None, sqlite_path: str = "study_bot.db"):
        self.database_url = (database_url or os.environ.get("DATABASE_URL") or "").strip()
        if self.database_url.startswith("postgres://"):
            self.database_url = "postgresql://" + self.database_url[len("postgres://") :]
        self.sqlite_path = sqlite_path
        self.use_postgres = bool(self.database_url and asyncpg is not None)
        self.fallback_reason: Optional[str] = None
        self.pool = None
        self.sqlite_conn: Optional[sqlite3.Connection] = None
        self._sqlite_lock = asyncio.Lock()

    async def connect(self):
        if self.use_postgres:
            try:
                self.pool = await asyncpg.create_pool(
                    dsn=self.database_url,
                    min_size=1,
                    max_size=10,
                    command_timeout=30,
                )
                await self._init_postgres_schema()
                self.fallback_reason = None
                print("[DB] Connected to Cloud PostgreSQL and verified all tables.")
                return
            except Exception as exc:
                self.fallback_reason = str(exc)
                print(f"[DB WARNING] PostgreSQL connection failed ({exc}). Falling back to SQLite.")
                self.use_postgres = False
        elif os.environ.get("DATABASE_URL") and asyncpg is None:
            self.fallback_reason = "asyncpg package is not installed"
            print("[DB WARNING] DATABASE_URL set, but asyncpg is not installed. Falling back to SQLite.")

        await self._init_sqlite_schema()
        print(f"[DB] Using local SQLite database at '{self.sqlite_path}'.")

    async def close(self):
        if self.pool:
            await self.pool.close()
        if self.sqlite_conn:
            self.sqlite_conn.close()

    async def _init_postgres_schema(self):
        async with self.pool.acquire() as conn:
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS guild_settings (
                    guild_id BIGINT PRIMARY KEY,
                    audit_channel_id BIGINT,
                    tempvoice_creator_id BIGINT,
                    tempvoice_category_id BIGINT,
                    tempvoice_name_template TEXT DEFAULT '{user}''s Room',
                    tempvoice_default_limit INTEGER DEFAULT 0,
                    untracked_vcs JSONB DEFAULT '[]'::jsonb,
                    untracked_temp_vcs JSONB DEFAULT '[]'::jsonb,
                    streak_min_minutes INTEGER DEFAULT 30,
                    streak_role_id BIGINT,
                    diary_forum_id BIGINT,
                    diary_ping_role_id BIGINT,
                    diary_prompt_text TEXT DEFAULT 'Evening check-in! What was your biggest focus win today, and what is #1 tomorrow?',
                    diary_coins_reward INTEGER DEFAULT 35,
                    diary_last_prompt_date TEXT DEFAULT '',
                    coins_per_hour INTEGER DEFAULT 100,
                    cam_ss_multiplier DOUBLE PRECISION DEFAULT 1.25,
                    task_create_coins INTEGER DEFAULT 10,
                    task_create_daily_cap INTEGER DEFAULT 10,
                    task_complete_coins INTEGER DEFAULT 25,
                    task_complete_daily_cap INTEGER DEFAULT 15,
                    daily_goal_hours DOUBLE PRECISION DEFAULT 2.0,
                    daily_goal_bonus_coins INTEGER DEFAULT 150,
                    modmail_forum_id BIGINT,
                    modmail_staff_role_id BIGINT,
                    focus_roles_json JSONB DEFAULT '[]'::jsonb,
                    weekly_recap_channel_id BIGINT,
                    weekly_recap_day INTEGER DEFAULT 6,
                    weekly_recap_hour INTEGER DEFAULT 21,
                    weekly_recap_minute INTEGER DEFAULT 0,
                    weekly_recap_ping_role_id BIGINT,
                    weekly_recap_custom_msg TEXT DEFAULT '',
                    weekly_recap_last_key TEXT DEFAULT '',
                    monthly_recap_channel_id BIGINT,
                    monthly_recap_day INTEGER DEFAULT 0,
                    monthly_recap_hour INTEGER DEFAULT 21,
                    monthly_recap_minute INTEGER DEFAULT 0,
                    monthly_recap_ping_role_id BIGINT,
                    monthly_recap_custom_msg TEXT DEFAULT '',
                    monthly_recap_last_key TEXT DEFAULT '',
                    custom_economy_rules JSONB DEFAULT '[]'::jsonb,
                    streak_freeze_price INTEGER DEFAULT 300
                );
            """)
            alter_guild_cols = [
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS audit_channel_id BIGINT;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS untracked_temp_vcs JSONB DEFAULT '[]'::jsonb;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS coins_per_hour INTEGER DEFAULT 100;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS cam_ss_multiplier DOUBLE PRECISION DEFAULT 1.25;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS task_create_coins INTEGER DEFAULT 10;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS task_create_daily_cap INTEGER DEFAULT 10;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS task_complete_coins INTEGER DEFAULT 25;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS task_complete_daily_cap INTEGER DEFAULT 15;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS daily_goal_hours DOUBLE PRECISION DEFAULT 2.0;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS daily_goal_bonus_coins INTEGER DEFAULT 150;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS modmail_forum_id BIGINT;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS modmail_staff_role_id BIGINT;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS focus_roles_json JSONB DEFAULT '[]'::jsonb;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS weekly_recap_channel_id BIGINT;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS weekly_recap_day INTEGER DEFAULT 6;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS weekly_recap_hour INTEGER DEFAULT 21;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS weekly_recap_minute INTEGER DEFAULT 0;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS weekly_recap_ping_role_id BIGINT;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS weekly_recap_custom_msg TEXT DEFAULT '';",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS weekly_recap_last_key TEXT DEFAULT '';",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS monthly_recap_channel_id BIGINT;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS monthly_recap_day INTEGER DEFAULT 0;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS monthly_recap_hour INTEGER DEFAULT 21;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS monthly_recap_minute INTEGER DEFAULT 0;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS monthly_recap_ping_role_id BIGINT;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS monthly_recap_custom_msg TEXT DEFAULT '';",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS monthly_recap_last_key TEXT DEFAULT '';",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS custom_economy_rules JSONB DEFAULT '[]'::jsonb;",
                "ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS streak_freeze_price INTEGER DEFAULT 300;",
            ]
            for stmt in alter_guild_cols:
                await conn.execute(stmt)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS user_vc_stats (
                    guild_id BIGINT NOT NULL,
                    user_id BIGINT NOT NULL,
                    total_seconds BIGINT DEFAULT 0,
                    plain_seconds BIGINT DEFAULT 0,
                    cam_seconds BIGINT DEFAULT 0,
                    ss_seconds BIGINT DEFAULT 0,
                    cam_ss_seconds BIGINT DEFAULT 0,
                    daily_seconds BIGINT DEFAULT 0,
                    weekly_seconds BIGINT DEFAULT 0,
                    monthly_seconds BIGINT DEFAULT 0,
                    last_daily_reset TEXT DEFAULT '',
                    last_weekly_reset TEXT DEFAULT '',
                    last_monthly_reset TEXT DEFAULT '',
                    PRIMARY KEY (guild_id, user_id)
                );
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS vc_session_logs (
                    id BIGSERIAL PRIMARY KEY,
                    guild_id BIGINT NOT NULL,
                    user_id BIGINT NOT NULL,
                    channel_id BIGINT NOT NULL,
                    bucket TEXT NOT NULL,
                    start_utc DOUBLE PRECISION NOT NULL,
                    end_utc DOUBLE PRECISION NOT NULL,
                    duration_seconds INTEGER NOT NULL
                );
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_vc_logs_guild_time ON vc_session_logs (guild_id, start_utc, end_utc);"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_vc_logs_user_time ON vc_session_logs (guild_id, user_id, start_utc, end_utc);"
            )

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS active_vc_checkpoints (
                    guild_id BIGINT NOT NULL,
                    user_id BIGINT NOT NULL,
                    channel_id BIGINT NOT NULL,
                    bucket TEXT NOT NULL,
                    session_start DOUBLE PRECISION NOT NULL,
                    last_checkpoint DOUBLE PRECISION NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS user_streaks (
                    guild_id BIGINT NOT NULL,
                    user_id BIGINT NOT NULL,
                    current_streak INTEGER DEFAULT 0,
                    longest_streak INTEGER DEFAULT 0,
                    last_completed_date TEXT DEFAULT '',
                    freeze_count INTEGER DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id)
                );
            """)
            await conn.execute("ALTER TABLE user_streaks ADD COLUMN IF NOT EXISTS freeze_count INTEGER DEFAULT 0;")

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS challenge_vcs (
                    guild_id BIGINT NOT NULL,
                    channel_id BIGINT NOT NULL,
                    mode TEXT NOT NULL,
                    grace_seconds INTEGER DEFAULT 30,
                    PRIMARY KEY (guild_id, channel_id)
                );
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS challenge_violations (
                    guild_id BIGINT NOT NULL,
                    user_id BIGINT NOT NULL,
                    channel_id BIGINT NOT NULL,
                    total_violations INTEGER DEFAULT 0,
                    last_violation_ist_date TEXT DEFAULT '',
                    daily_violations INTEGER DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id, channel_id)
                );
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS voice_ranks (
                    guild_id BIGINT NOT NULL,
                    role_id BIGINT NOT NULL,
                    required_hours DOUBLE PRECISION NOT NULL,
                    badge TEXT DEFAULT '🏅',
                    PRIMARY KEY (guild_id, role_id)
                );
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS economy_wallets (
                    guild_id BIGINT NOT NULL,
                    user_id BIGINT NOT NULL,
                    balance BIGINT DEFAULT 0,
                    unrewarded_seconds DOUBLE PRECISION DEFAULT 0.0,
                    last_daily_ist_date TEXT DEFAULT '',
                    task_create_date TEXT DEFAULT '',
                    task_create_count_today INTEGER DEFAULT 0,
                    task_complete_date TEXT DEFAULT '',
                    task_complete_count_today INTEGER DEFAULT 0,
                    last_goal_bonus_ist_date TEXT DEFAULT '',
                    PRIMARY KEY (guild_id, user_id)
                );
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS shop_roles (
                    guild_id BIGINT NOT NULL,
                    role_id BIGINT NOT NULL,
                    price BIGINT NOT NULL,
                    duration_days INTEGER,
                    description TEXT DEFAULT '',
                    PRIMARY KEY (guild_id, role_id)
                );
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS active_role_rentals (
                    guild_id BIGINT NOT NULL,
                    user_id BIGINT NOT NULL,
                    role_id BIGINT NOT NULL,
                    expires_at DOUBLE PRECISION NOT NULL,
                    PRIMARY KEY (guild_id, user_id, role_id)
                );
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS temp_voice_rooms (
                    channel_id BIGINT PRIMARY KEY,
                    guild_id BIGINT NOT NULL,
                    owner_id BIGINT NOT NULL,
                    chat_locked BOOLEAN DEFAULT FALSE
                );
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS user_tasks (
                    id BIGSERIAL PRIMARY KEY,
                    guild_id BIGINT NOT NULL,
                    user_id BIGINT NOT NULL,
                    title TEXT NOT NULL,
                    due_text TEXT DEFAULT '',
                    completed BOOLEAN DEFAULT FALSE,
                    reward_paid BOOLEAN DEFAULT FALSE,
                    created_at DOUBLE PRECISION NOT NULL
                );
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS user_diaries (
                    guild_id BIGINT NOT NULL,
                    user_id BIGINT NOT NULL,
                    thread_id BIGINT NOT NULL,
                    entry_count INTEGER DEFAULT 0,
                    diary_streak INTEGER DEFAULT 0,
                    last_entry_date TEXT DEFAULT '',
                    PRIMARY KEY (guild_id, user_id)
                );
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS saved_embeds (
                    guild_id BIGINT NOT NULL,
                    preset_name TEXT NOT NULL,
                    embeds_json JSONB NOT NULL DEFAULT '[]'::jsonb,
                    buttons_json JSONB NOT NULL DEFAULT '[]'::jsonb,
                    outside_text TEXT DEFAULT '',
                    posted_channel_id BIGINT,
                    posted_message_id BIGINT,
                    PRIMARY KEY (guild_id, preset_name)
                );
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS role_panels (
                    guild_id BIGINT NOT NULL,
                    panel_name TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    color INTEGER DEFAULT 5793266,
                    single_choice BOOLEAN DEFAULT FALSE,
                    items_json JSONB NOT NULL DEFAULT '[]'::jsonb,
                    channel_id BIGINT,
                    message_id BIGINT,
                    PRIMARY KEY (guild_id, panel_name)
                );
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS modmail_tickets (
                    guild_id BIGINT NOT NULL,
                    user_id BIGINT NOT NULL,
                    thread_id BIGINT NOT NULL,
                    status TEXT DEFAULT 'open',
                    created_at DOUBLE PRECISION NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS pomodoro_user_prefs (
                    guild_id BIGINT NOT NULL,
                    user_id BIGINT NOT NULL,
                    mentions_enabled BOOLEAN DEFAULT TRUE,
                    PRIMARY KEY (guild_id, user_id)
                );
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS user_quests (
                    guild_id BIGINT NOT NULL,
                    user_id BIGINT NOT NULL,
                    daily_date TEXT DEFAULT '',
                    daily_claimed_json JSONB DEFAULT '[]'::jsonb,
                    weekly_key TEXT DEFAULT '',
                    weekly_claimed_json JSONB DEFAULT '[]'::jsonb,
                    PRIMARY KEY (guild_id, user_id)
                );
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS study_buddies (
                    guild_id BIGINT NOT NULL,
                    user_a BIGINT NOT NULL,
                    user_b BIGINT NOT NULL,
                    coop_streak INTEGER DEFAULT 0,
                    last_coop_date TEXT DEFAULT '',
                    PRIMARY KEY (guild_id, user_a)
                );
            """)

    async def _init_sqlite_schema(self):
        async with self._sqlite_lock:
            self.sqlite_conn = sqlite3.connect(self.sqlite_path, check_same_thread=False)
            self.sqlite_conn.row_factory = sqlite3.Row
            cur = self.sqlite_conn.cursor()
            cur.executescript("""
                CREATE TABLE IF NOT EXISTS guild_settings (
                    guild_id INTEGER PRIMARY KEY,
                    audit_channel_id INTEGER,
                    tempvoice_creator_id INTEGER,
                    tempvoice_category_id INTEGER,
                    tempvoice_name_template TEXT DEFAULT '{user}''s Room',
                    tempvoice_default_limit INTEGER DEFAULT 0,
                    untracked_vcs TEXT DEFAULT '[]',
                    untracked_temp_vcs TEXT DEFAULT '[]',
                    streak_min_minutes INTEGER DEFAULT 30,
                    streak_role_id INTEGER,
                    diary_forum_id INTEGER,
                    diary_ping_role_id INTEGER,
                    diary_prompt_text TEXT DEFAULT 'Evening check-in! What was your biggest focus win today, and what is #1 tomorrow?',
                    diary_coins_reward INTEGER DEFAULT 35,
                    diary_last_prompt_date TEXT DEFAULT '',
                    coins_per_hour INTEGER DEFAULT 100,
                    cam_ss_multiplier REAL DEFAULT 1.25,
                    task_create_coins INTEGER DEFAULT 10,
                    task_create_daily_cap INTEGER DEFAULT 10,
                    task_complete_coins INTEGER DEFAULT 25,
                    task_complete_daily_cap INTEGER DEFAULT 15,
                    daily_goal_hours REAL DEFAULT 2.0,
                    daily_goal_bonus_coins INTEGER DEFAULT 150,
                    modmail_forum_id INTEGER,
                    modmail_staff_role_id INTEGER,
                    focus_roles_json TEXT DEFAULT '[]',
                    weekly_recap_channel_id INTEGER,
                    weekly_recap_day INTEGER DEFAULT 6,
                    weekly_recap_hour INTEGER DEFAULT 21,
                    weekly_recap_minute INTEGER DEFAULT 0,
                    weekly_recap_ping_role_id INTEGER,
                    weekly_recap_custom_msg TEXT DEFAULT '',
                    weekly_recap_last_key TEXT DEFAULT '',
                    monthly_recap_channel_id INTEGER,
                    monthly_recap_day INTEGER DEFAULT 0,
                    monthly_recap_hour INTEGER DEFAULT 21,
                    monthly_recap_minute INTEGER DEFAULT 0,
                    monthly_recap_ping_role_id INTEGER,
                    monthly_recap_custom_msg TEXT DEFAULT '',
                    monthly_recap_last_key TEXT DEFAULT '',
                    custom_economy_rules TEXT DEFAULT '[]',
                    streak_freeze_price INTEGER DEFAULT 300
                );

                CREATE TABLE IF NOT EXISTS user_vc_stats (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    total_seconds INTEGER DEFAULT 0,
                    plain_seconds INTEGER DEFAULT 0,
                    cam_seconds INTEGER DEFAULT 0,
                    ss_seconds INTEGER DEFAULT 0,
                    cam_ss_seconds INTEGER DEFAULT 0,
                    daily_seconds INTEGER DEFAULT 0,
                    weekly_seconds INTEGER DEFAULT 0,
                    monthly_seconds INTEGER DEFAULT 0,
                    last_daily_reset TEXT DEFAULT '',
                    last_weekly_reset TEXT DEFAULT '',
                    last_monthly_reset TEXT DEFAULT '',
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS vc_session_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    bucket TEXT NOT NULL,
                    start_utc REAL NOT NULL,
                    end_utc REAL NOT NULL,
                    duration_seconds INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS active_vc_checkpoints (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    bucket TEXT NOT NULL,
                    session_start REAL NOT NULL,
                    last_checkpoint REAL NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS user_streaks (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    current_streak INTEGER DEFAULT 0,
                    longest_streak INTEGER DEFAULT 0,
                    last_completed_date TEXT DEFAULT '',
                    freeze_count INTEGER DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS challenge_vcs (
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    mode TEXT NOT NULL,
                    grace_seconds INTEGER DEFAULT 30,
                    PRIMARY KEY (guild_id, channel_id)
                );

                CREATE TABLE IF NOT EXISTS challenge_violations (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    total_violations INTEGER DEFAULT 0,
                    last_violation_ist_date TEXT DEFAULT '',
                    daily_violations INTEGER DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id, channel_id)
                );

                CREATE TABLE IF NOT EXISTS voice_ranks (
                    guild_id INTEGER NOT NULL,
                    role_id INTEGER NOT NULL,
                    required_hours REAL NOT NULL,
                    badge TEXT DEFAULT '🏅',
                    PRIMARY KEY (guild_id, role_id)
                );

                CREATE TABLE IF NOT EXISTS economy_wallets (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    balance INTEGER DEFAULT 0,
                    unrewarded_seconds REAL DEFAULT 0.0,
                    last_daily_ist_date TEXT DEFAULT '',
                    task_create_date TEXT DEFAULT '',
                    task_create_count_today INTEGER DEFAULT 0,
                    task_complete_date TEXT DEFAULT '',
                    task_complete_count_today INTEGER DEFAULT 0,
                    last_goal_bonus_ist_date TEXT DEFAULT '',
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS shop_roles (
                    guild_id INTEGER NOT NULL,
                    role_id INTEGER NOT NULL,
                    price INTEGER NOT NULL,
                    duration_days INTEGER,
                    description TEXT DEFAULT '',
                    PRIMARY KEY (guild_id, role_id)
                );

                CREATE TABLE IF NOT EXISTS active_role_rentals (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    role_id INTEGER NOT NULL,
                    expires_at REAL NOT NULL,
                    PRIMARY KEY (guild_id, user_id, role_id)
                );

                CREATE TABLE IF NOT EXISTS temp_voice_rooms (
                    channel_id INTEGER PRIMARY KEY,
                    guild_id INTEGER NOT NULL,
                    owner_id INTEGER NOT NULL,
                    chat_locked INTEGER DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS user_tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    due_text TEXT DEFAULT '',
                    completed INTEGER DEFAULT 0,
                    reward_paid INTEGER DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS user_diaries (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    thread_id INTEGER NOT NULL,
                    entry_count INTEGER DEFAULT 0,
                    diary_streak INTEGER DEFAULT 0,
                    last_entry_date TEXT DEFAULT '',
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS saved_embeds (
                    guild_id INTEGER NOT NULL,
                    preset_name TEXT NOT NULL,
                    embeds_json TEXT NOT NULL DEFAULT '[]',
                    buttons_json TEXT NOT NULL DEFAULT '[]',
                    outside_text TEXT DEFAULT '',
                    posted_channel_id INTEGER,
                    posted_message_id INTEGER,
                    PRIMARY KEY (guild_id, preset_name)
                );

                CREATE TABLE IF NOT EXISTS role_panels (
                    guild_id INTEGER NOT NULL,
                    panel_name TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    color INTEGER DEFAULT 5793266,
                    single_choice INTEGER DEFAULT 0,
                    items_json TEXT NOT NULL DEFAULT '[]',
                    channel_id INTEGER,
                    message_id INTEGER,
                    PRIMARY KEY (guild_id, panel_name)
                );

                CREATE TABLE IF NOT EXISTS modmail_tickets (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    thread_id INTEGER NOT NULL,
                    status TEXT DEFAULT 'open',
                    created_at REAL NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS pomodoro_user_prefs (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    mentions_enabled INTEGER DEFAULT 1,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS user_quests (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    daily_date TEXT DEFAULT '',
                    daily_claimed_json TEXT DEFAULT '[]',
                    weekly_key TEXT DEFAULT '',
                    weekly_claimed_json TEXT DEFAULT '[]',
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS study_buddies (
                    guild_id INTEGER NOT NULL,
                    user_a INTEGER NOT NULL,
                    user_b INTEGER NOT NULL,
                    coop_streak INTEGER DEFAULT 0,
                    last_coop_date TEXT DEFAULT '',
                    PRIMARY KEY (guild_id, user_a)
                );
            """)
            migrations = [
                "ALTER TABLE guild_settings ADD COLUMN audit_channel_id INTEGER",
                "ALTER TABLE guild_settings ADD COLUMN untracked_temp_vcs TEXT DEFAULT '[]'",
                "ALTER TABLE guild_settings ADD COLUMN coins_per_hour INTEGER DEFAULT 100",
                "ALTER TABLE guild_settings ADD COLUMN cam_ss_multiplier REAL DEFAULT 1.25",
                "ALTER TABLE guild_settings ADD COLUMN task_create_coins INTEGER DEFAULT 10",
                "ALTER TABLE guild_settings ADD COLUMN task_create_daily_cap INTEGER DEFAULT 10",
                "ALTER TABLE guild_settings ADD COLUMN task_complete_coins INTEGER DEFAULT 25",
                "ALTER TABLE guild_settings ADD COLUMN task_complete_daily_cap INTEGER DEFAULT 15",
                "ALTER TABLE guild_settings ADD COLUMN daily_goal_hours REAL DEFAULT 2.0",
                "ALTER TABLE guild_settings ADD COLUMN daily_goal_bonus_coins INTEGER DEFAULT 150",
                "ALTER TABLE guild_settings ADD COLUMN modmail_forum_id INTEGER",
                "ALTER TABLE guild_settings ADD COLUMN modmail_staff_role_id INTEGER",
                "ALTER TABLE guild_settings ADD COLUMN focus_roles_json TEXT DEFAULT '[]'",
                "ALTER TABLE guild_settings ADD COLUMN weekly_recap_channel_id INTEGER",
                "ALTER TABLE guild_settings ADD COLUMN weekly_recap_day INTEGER DEFAULT 6",
                "ALTER TABLE guild_settings ADD COLUMN weekly_recap_hour INTEGER DEFAULT 21",
                "ALTER TABLE guild_settings ADD COLUMN weekly_recap_minute INTEGER DEFAULT 0",
                "ALTER TABLE guild_settings ADD COLUMN weekly_recap_ping_role_id INTEGER",
                "ALTER TABLE guild_settings ADD COLUMN weekly_recap_custom_msg TEXT DEFAULT ''",
                "ALTER TABLE guild_settings ADD COLUMN weekly_recap_last_key TEXT DEFAULT ''",
                "ALTER TABLE guild_settings ADD COLUMN monthly_recap_channel_id INTEGER",
                "ALTER TABLE guild_settings ADD COLUMN monthly_recap_day INTEGER DEFAULT 0",
                "ALTER TABLE guild_settings ADD COLUMN monthly_recap_hour INTEGER DEFAULT 21",
                "ALTER TABLE guild_settings ADD COLUMN monthly_recap_minute INTEGER DEFAULT 0",
                "ALTER TABLE guild_settings ADD COLUMN monthly_recap_ping_role_id INTEGER",
                "ALTER TABLE guild_settings ADD COLUMN monthly_recap_custom_msg TEXT DEFAULT ''",
                "ALTER TABLE guild_settings ADD COLUMN monthly_recap_last_key TEXT DEFAULT ''",
                "ALTER TABLE guild_settings ADD COLUMN custom_economy_rules TEXT DEFAULT '[]'",
                "ALTER TABLE guild_settings ADD COLUMN streak_freeze_price INTEGER DEFAULT 300",
                "ALTER TABLE user_streaks ADD COLUMN freeze_count INTEGER DEFAULT 0",
            ]
            for stmt in migrations:
                try:
                    cur.execute(stmt)
                except sqlite3.OperationalError:
                    pass
            self.sqlite_conn.commit()

    # -------------------- Guild Settings --------------------

    async def get_guild_settings(self, guild_id: int) -> dict:
        json_fields = ("untracked_vcs", "untracked_temp_vcs", "focus_roles_json", "custom_economy_rules")
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO guild_settings (guild_id) VALUES ($1) ON CONFLICT (guild_id) DO NOTHING",
                    guild_id,
                )
                row = await conn.fetchrow("SELECT * FROM guild_settings WHERE guild_id = $1", guild_id)
                data = dict(row)
                for jf in json_fields:
                    if isinstance(data.get(jf), str):
                        data[jf] = json.loads(data[jf])
                    elif data.get(jf) is None:
                        data[jf] = []
                return data

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("INSERT OR IGNORE INTO guild_settings (guild_id) VALUES (?)", (guild_id,))
            self.sqlite_conn.commit()
            cur.execute("SELECT * FROM guild_settings WHERE guild_id = ?", (guild_id,))
            row = cur.fetchone()
            data = dict(row)
            for jf in json_fields:
                data[jf] = json.loads(data.get(jf) or "[]")
            return data

    async def update_guild_setting(self, guild_id: int, column: str, value):
        json_cols = {"untracked_vcs", "untracked_temp_vcs", "focus_roles_json", "custom_economy_rules"}
        allowed_cols = {
            "audit_channel_id", "tempvoice_creator_id", "tempvoice_category_id",
            "tempvoice_name_template", "tempvoice_default_limit",
            "untracked_vcs", "untracked_temp_vcs", "streak_min_minutes",
            "streak_role_id", "diary_forum_id", "diary_ping_role_id",
            "diary_prompt_text", "diary_coins_reward", "diary_last_prompt_date",
            "coins_per_hour", "cam_ss_multiplier", "task_create_coins",
            "task_create_daily_cap", "task_complete_coins", "task_complete_daily_cap",
            "daily_goal_hours", "daily_goal_bonus_coins", "modmail_forum_id",
            "modmail_staff_role_id", "focus_roles_json", "weekly_recap_channel_id",
            "weekly_recap_day", "weekly_recap_hour", "weekly_recap_minute",
            "weekly_recap_ping_role_id", "weekly_recap_custom_msg", "weekly_recap_last_key",
            "monthly_recap_channel_id", "monthly_recap_day", "monthly_recap_hour",
            "monthly_recap_minute", "monthly_recap_ping_role_id", "monthly_recap_custom_msg",
            "monthly_recap_last_key", "custom_economy_rules", "streak_freeze_price",
        }
        if column not in allowed_cols:
            raise ValueError(f"Invalid column name: {column}")

        await self.get_guild_settings(guild_id)
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                if column in json_cols:
                    await conn.execute(
                        f"UPDATE guild_settings SET {column} = $1::jsonb WHERE guild_id = $2",
                        json.dumps(value),
                        guild_id,
                    )
                else:
                    await conn.execute(
                        f"UPDATE guild_settings SET {column} = $1 WHERE guild_id = $2",
                        value,
                        guild_id,
                    )
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            store_val = json.dumps(value) if column in json_cols else value
            if isinstance(store_val, bool):
                store_val = int(store_val)
            cur.execute(f"UPDATE guild_settings SET {column} = ? WHERE guild_id = ?", (store_val, guild_id))
            self.sqlite_conn.commit()

    # -------------------- VC Stats & Session Logs --------------------

    async def get_user_vc_stats(self, guild_id: int, user_id: int) -> dict:
        today_str = get_ist_date_str()
        week_str = get_ist_week_str()
        month_str = get_ist_month_str()

        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO user_vc_stats (guild_id, user_id, last_daily_reset, last_weekly_reset, last_monthly_reset)
                    VALUES ($1, $2, $3, $4, $5)
                    ON CONFLICT (guild_id, user_id) DO NOTHING
                """, guild_id, user_id, today_str, week_str, month_str)
                row = await conn.fetchrow(
                    "SELECT * FROM user_vc_stats WHERE guild_id = $1 AND user_id = $2",
                    guild_id, user_id,
                )
                data = dict(row)
                daily_sec = 0 if data["last_daily_reset"] != today_str else int(data["daily_seconds"])
                weekly_sec = 0 if data["last_weekly_reset"] != week_str else int(data["weekly_seconds"])
                monthly_sec = 0 if data["last_monthly_reset"] != month_str else int(data["monthly_seconds"])
                if (
                    daily_sec != int(data["daily_seconds"])
                    or weekly_sec != int(data["weekly_seconds"])
                    or monthly_sec != int(data["monthly_seconds"])
                ):
                    await conn.execute("""
                        UPDATE user_vc_stats
                        SET daily_seconds = $1, weekly_seconds = $2, monthly_seconds = $3,
                            last_daily_reset = $4, last_weekly_reset = $5, last_monthly_reset = $6
                        WHERE guild_id = $7 AND user_id = $8
                    """, daily_sec, weekly_sec, monthly_sec, today_str, week_str, month_str, guild_id, user_id)
                data.update({
                    "daily_seconds": daily_sec,
                    "weekly_seconds": weekly_sec,
                    "monthly_seconds": monthly_sec,
                    "last_daily_reset": today_str,
                    "last_weekly_reset": week_str,
                    "last_monthly_reset": month_str,
                })
                return data

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("""
                INSERT OR IGNORE INTO user_vc_stats (guild_id, user_id, last_daily_reset, last_weekly_reset, last_monthly_reset)
                VALUES (?, ?, ?, ?, ?)
            """, (guild_id, user_id, today_str, week_str, month_str))
            self.sqlite_conn.commit()
            cur.execute("SELECT * FROM user_vc_stats WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
            data = dict(cur.fetchone())
            daily_sec = 0 if data["last_daily_reset"] != today_str else int(data["daily_seconds"])
            weekly_sec = 0 if data["last_weekly_reset"] != week_str else int(data["weekly_seconds"])
            monthly_sec = 0 if data["last_monthly_reset"] != month_str else int(data["monthly_seconds"])
            if (
                daily_sec != int(data["daily_seconds"])
                or weekly_sec != int(data["weekly_seconds"])
                or monthly_sec != int(data["monthly_seconds"])
            ):
                cur.execute("""
                    UPDATE user_vc_stats
                    SET daily_seconds = ?, weekly_seconds = ?, monthly_seconds = ?,
                        last_daily_reset = ?, last_weekly_reset = ?, last_monthly_reset = ?
                    WHERE guild_id = ? AND user_id = ?
                """, (daily_sec, weekly_sec, monthly_sec, today_str, week_str, month_str, guild_id, user_id))
                self.sqlite_conn.commit()
            data.update({
                "daily_seconds": daily_sec,
                "weekly_seconds": weekly_sec,
                "monthly_seconds": monthly_sec,
                "last_daily_reset": today_str,
                "last_weekly_reset": week_str,
                "last_monthly_reset": month_str,
            })
            return data

    async def add_vc_time(
        self,
        guild_id: int,
        user_id: int,
        seconds: int,
        bucket: str,
        channel_id: Optional[int] = None,
        start_utc: Optional[datetime.datetime] = None,
        end_utc: Optional[datetime.datetime] = None,
    ):
        if int(seconds) == 0:
            return
        await self.get_user_vc_stats(guild_id, user_id)
        bucket_col = {
            "plain": "plain_seconds",
            "cam": "cam_seconds",
            "ss": "ss_seconds",
            "cam_ss": "cam_ss_seconds",
        }.get(bucket, "plain_seconds")

        end_dt = end_utc or datetime.datetime.now(UTC)
        start_dt = start_utc or (end_dt - datetime.timedelta(seconds=abs(int(seconds))))
        sec_val = int(seconds)

        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute(f"""
                    UPDATE user_vc_stats
                    SET total_seconds = GREATEST(0, total_seconds + $1),
                        {bucket_col} = GREATEST(0, {bucket_col} + $1),
                        daily_seconds = GREATEST(0, daily_seconds + $1),
                        weekly_seconds = GREATEST(0, weekly_seconds + $1),
                        monthly_seconds = GREATEST(0, monthly_seconds + $1)
                    WHERE guild_id = $2 AND user_id = $3
                """, sec_val, guild_id, user_id)
                await conn.execute("""
                    INSERT INTO vc_session_logs (guild_id, user_id, channel_id, bucket, start_utc, end_utc, duration_seconds)
                    VALUES ($1, $2, $3, $4, $5, $6, $7)
                """, guild_id, user_id, int(channel_id or 0), bucket, start_dt.timestamp(), end_dt.timestamp(), sec_val)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute(f"""
                UPDATE user_vc_stats
                SET total_seconds = MAX(0, total_seconds + ?),
                    {bucket_col} = MAX(0, {bucket_col} + ?),
                    daily_seconds = MAX(0, daily_seconds + ?),
                    weekly_seconds = MAX(0, weekly_seconds + ?),
                    monthly_seconds = MAX(0, monthly_seconds + ?)
                WHERE guild_id = ? AND user_id = ?
            """, (sec_val, sec_val, sec_val, sec_val, sec_val, guild_id, user_id))
            cur.execute("""
                INSERT INTO vc_session_logs (guild_id, user_id, channel_id, bucket, start_utc, end_utc, duration_seconds)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (guild_id, user_id, int(channel_id or 0), bucket, start_dt.timestamp(), end_dt.timestamp(), sec_val))
            self.sqlite_conn.commit()

    async def get_vc_interval_totals(
        self,
        guild_id: int,
        start_utc: datetime.datetime,
        end_utc: datetime.datetime,
        user_id: Optional[int] = None,
    ) -> dict[int, dict[str, int]]:
        """Query exact logged VC seconds overlapping [start_utc, end_utc] split by bucket."""
        s_ts = start_utc.timestamp()
        e_ts = end_utc.timestamp()
        totals: dict[int, dict[str, int]] = {}

        def _acc(uid: int, bkt: str, seg_start: float, seg_end: float, raw_dur: int):
            if raw_dur < 0:
                entry = totals.setdefault(uid, {"total": 0, "plain": 0, "cam": 0, "ss": 0, "cam_ss": 0})
                entry["total"] += raw_dur
                entry[bkt if bkt in entry else "plain"] += raw_dur
                return
            ov_start = max(seg_start, s_ts)
            ov_end = min(seg_end, e_ts)
            if ov_end <= ov_start:
                return
            dur = int(round(ov_end - ov_start))
            if dur <= 0:
                return
            entry = totals.setdefault(uid, {"total": 0, "plain": 0, "cam": 0, "ss": 0, "cam_ss": 0})
            entry["total"] += dur
            entry[bkt if bkt in entry else "plain"] += dur

        if self.use_postgres:
            async with self.pool.acquire() as conn:
                if user_id is not None:
                    rows = await conn.fetch("""
                        SELECT user_id, bucket, start_utc, end_utc, duration_seconds
                        FROM vc_session_logs
                        WHERE guild_id = $1 AND user_id = $2 AND end_utc > $3 AND start_utc < $4
                    """, guild_id, user_id, s_ts, e_ts)
                else:
                    rows = await conn.fetch("""
                        SELECT user_id, bucket, start_utc, end_utc, duration_seconds
                        FROM vc_session_logs
                        WHERE guild_id = $1 AND end_utc > $2 AND start_utc < $3
                    """, guild_id, s_ts, e_ts)
                for r in rows:
                    _acc(int(r["user_id"]), str(r["bucket"]), float(r["start_utc"]), float(r["end_utc"]), int(r["duration_seconds"]))
            return totals

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            if user_id is not None:
                cur.execute("""
                    SELECT user_id, bucket, start_utc, end_utc, duration_seconds
                    FROM vc_session_logs
                    WHERE guild_id = ? AND user_id = ? AND end_utc > ? AND start_utc < ?
                """, (guild_id, user_id, s_ts, e_ts))
            else:
                cur.execute("""
                    SELECT user_id, bucket, start_utc, end_utc, duration_seconds
                    FROM vc_session_logs
                    WHERE guild_id = ? AND end_utc > ? AND start_utc < ?
                """, (guild_id, s_ts, e_ts))
            for r in cur.fetchall():
                _acc(int(r["user_id"]), str(r["bucket"]), float(r["start_utc"]), float(r["end_utc"]), int(r["duration_seconds"]))
        return totals

    async def get_leaderboard_rows(self, guild_id: int, field: str = "total_seconds", limit: int = 1000) -> list[dict]:
        allowed_fields = {
            "total_seconds", "plain_seconds", "cam_seconds",
            "ss_seconds", "cam_ss_seconds", "daily_seconds",
            "weekly_seconds", "monthly_seconds",
        }
        col = field if field in allowed_fields else "total_seconds"
        today_str = get_ist_date_str()
        week_str = get_ist_week_str()
        month_str = get_ist_month_str()

        if self.use_postgres:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch(f"""
                    SELECT user_id, total_seconds, plain_seconds, cam_seconds, ss_seconds, cam_ss_seconds,
                           CASE WHEN last_daily_reset = $2 THEN daily_seconds ELSE 0 END AS daily_seconds,
                           CASE WHEN last_weekly_reset = $3 THEN weekly_seconds ELSE 0 END AS weekly_seconds,
                           CASE WHEN last_monthly_reset = $4 THEN monthly_seconds ELSE 0 END AS monthly_seconds
                    FROM user_vc_stats
                    WHERE guild_id = $1
                    ORDER BY {col} DESC
                    LIMIT $5
                """, guild_id, today_str, week_str, month_str, limit)
                return [dict(r) for r in rows]

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute(f"""
                SELECT user_id, total_seconds, plain_seconds, cam_seconds, ss_seconds, cam_ss_seconds,
                       CASE WHEN last_daily_reset = ? THEN daily_seconds ELSE 0 END AS daily_seconds,
                       CASE WHEN last_weekly_reset = ? THEN weekly_seconds ELSE 0 END AS weekly_seconds,
                       CASE WHEN last_monthly_reset = ? THEN monthly_seconds ELSE 0 END AS monthly_seconds
                FROM user_vc_stats
                WHERE guild_id = ?
                ORDER BY {col} DESC
                LIMIT ?
            """, (today_str, week_str, month_str, guild_id, limit))
            return [dict(r) for r in cur.fetchall()]

    # -------------------- Checkpoints --------------------

    async def upsert_checkpoint(
        self,
        guild_id: int,
        user_id: int,
        channel_id: int,
        bucket: str,
        session_start: float,
        last_checkpoint: float,
    ):
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO active_vc_checkpoints (guild_id, user_id, channel_id, bucket, session_start, last_checkpoint)
                    VALUES ($1, $2, $3, $4, $5, $6)
                    ON CONFLICT (guild_id, user_id)
                    DO UPDATE SET channel_id = EXCLUDED.channel_id,
                                  bucket = EXCLUDED.bucket,
                                  session_start = EXCLUDED.session_start,
                                  last_checkpoint = EXCLUDED.last_checkpoint
                """, guild_id, user_id, channel_id, bucket, session_start, last_checkpoint)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("""
                INSERT INTO active_vc_checkpoints (guild_id, user_id, channel_id, bucket, session_start, last_checkpoint)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id)
                DO UPDATE SET channel_id = excluded.channel_id,
                              bucket = excluded.bucket,
                              session_start = excluded.session_start,
                              last_checkpoint = excluded.last_checkpoint
            """, (guild_id, user_id, channel_id, bucket, session_start, last_checkpoint))
            self.sqlite_conn.commit()

    async def delete_checkpoint(self, guild_id: int, user_id: int):
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("DELETE FROM active_vc_checkpoints WHERE guild_id = $1 AND user_id = $2", guild_id, user_id)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("DELETE FROM active_vc_checkpoints WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
            self.sqlite_conn.commit()

    async def get_all_checkpoints(self) -> list[dict]:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM active_vc_checkpoints")
                return [dict(r) for r in rows]

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("SELECT * FROM active_vc_checkpoints")
            return [dict(r) for r in cur.fetchall()]

    # -------------------- Streaks --------------------

    async def get_user_streak(self, guild_id: int, user_id: int) -> dict:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO user_streaks (guild_id, user_id) VALUES ($1, $2) ON CONFLICT (guild_id, user_id) DO NOTHING",
                    guild_id, user_id,
                )
                row = await conn.fetchrow("SELECT * FROM user_streaks WHERE guild_id = $1 AND user_id = $2", guild_id, user_id)
                return dict(row)

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("INSERT OR IGNORE INTO user_streaks (guild_id, user_id) VALUES (?, ?)", (guild_id, user_id))
            self.sqlite_conn.commit()
            cur.execute("SELECT * FROM user_streaks WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
            return dict(cur.fetchone())

    async def update_user_streak(
        self,
        guild_id: int,
        user_id: int,
        current_streak: int,
        longest_streak: int,
        last_date: str,
        freeze_count: Optional[int] = None,
    ):
        if freeze_count is None:
            st = await self.get_user_streak(guild_id, user_id)
            freeze_count = int(st.get("freeze_count", 0))
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("""
                    UPDATE user_streaks
                    SET current_streak = $1, longest_streak = $2, last_completed_date = $3, freeze_count = $4
                    WHERE guild_id = $5 AND user_id = $6
                """, current_streak, longest_streak, last_date, freeze_count, guild_id, user_id)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("""
                UPDATE user_streaks
                SET current_streak = ?, longest_streak = ?, last_completed_date = ?, freeze_count = ?
                WHERE guild_id = ? AND user_id = ?
            """, (current_streak, longest_streak, last_date, freeze_count, guild_id, user_id))
            self.sqlite_conn.commit()

    async def add_streak_freezes(self, guild_id: int, user_id: int, delta: int) -> int:
        st = await self.get_user_streak(guild_id, user_id)
        new_count = max(0, int(st.get("freeze_count", 0)) + int(delta))
        await self.update_user_streak(
            guild_id,
            user_id,
            int(st["current_streak"]),
            int(st["longest_streak"]),
            st["last_completed_date"],
            freeze_count=new_count,
        )
        return new_count

    async def get_all_streaks_for_guild(self, guild_id: int) -> list[dict]:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM user_streaks WHERE guild_id = $1", guild_id)
                return [dict(r) for r in rows]

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("SELECT * FROM user_streaks WHERE guild_id = ?", (guild_id,))
            return [dict(r) for r in cur.fetchall()]

    # -------------------- Challenge VCs --------------------

    async def set_challenge_vc(self, guild_id: int, channel_id: int, mode: str, grace_seconds: int = 30):
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO challenge_vcs (guild_id, channel_id, mode, grace_seconds)
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (guild_id, channel_id)
                    DO UPDATE SET mode = EXCLUDED.mode, grace_seconds = EXCLUDED.grace_seconds
                """, guild_id, channel_id, mode, grace_seconds)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("""
                INSERT INTO challenge_vcs (guild_id, channel_id, mode, grace_seconds)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(guild_id, channel_id)
                DO UPDATE SET mode = excluded.mode, grace_seconds = excluded.grace_seconds
            """, (guild_id, channel_id, mode, grace_seconds))
            self.sqlite_conn.commit()

    async def remove_challenge_vc(self, guild_id: int, channel_id: int):
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("DELETE FROM challenge_vcs WHERE guild_id = $1 AND channel_id = $2", guild_id, channel_id)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("DELETE FROM challenge_vcs WHERE guild_id = ? AND channel_id = ?", (guild_id, channel_id))
            self.sqlite_conn.commit()

    async def get_challenge_vc(self, guild_id: int, channel_id: int) -> Optional[dict]:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM challenge_vcs WHERE guild_id = $1 AND channel_id = $2", guild_id, channel_id)
                return dict(row) if row else None

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("SELECT * FROM challenge_vcs WHERE guild_id = ? AND channel_id = ?", (guild_id, channel_id))
            row = cur.fetchone()
            return dict(row) if row else None

    async def record_challenge_violation(self, guild_id: int, user_id: int, channel_id: int) -> dict:
        today_str = get_ist_date_str()
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("""
                    SELECT * FROM challenge_violations
                    WHERE guild_id = $1 AND user_id = $2 AND channel_id = $3
                """, guild_id, user_id, channel_id)
                if not row:
                    await conn.execute("""
                        INSERT INTO challenge_violations (guild_id, user_id, channel_id, total_violations, last_violation_ist_date, daily_violations)
                        VALUES ($1, $2, $3, 1, $4, 1)
                    """, guild_id, user_id, channel_id, today_str)
                    return {"total_violations": 1, "daily_violations": 1}

                daily_v = int(row["daily_violations"]) + 1 if row["last_violation_ist_date"] == today_str else 1
                total_v = int(row["total_violations"]) + 1
                await conn.execute("""
                    UPDATE challenge_violations
                    SET total_violations = $1, last_violation_ist_date = $2, daily_violations = $3
                    WHERE guild_id = $4 AND user_id = $5 AND channel_id = $6
                """, total_v, today_str, daily_v, guild_id, user_id, channel_id)
                return {"total_violations": total_v, "daily_violations": daily_v}

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("""
                SELECT * FROM challenge_violations
                WHERE guild_id = ? AND user_id = ? AND channel_id = ?
            """, (guild_id, user_id, channel_id))
            row = cur.fetchone()
            if not row:
                cur.execute("""
                    INSERT INTO challenge_violations (guild_id, user_id, channel_id, total_violations, last_violation_ist_date, daily_violations)
                    VALUES (?, ?, ?, 1, ?, 1)
                """, (guild_id, user_id, channel_id, today_str))
                self.sqlite_conn.commit()
                return {"total_violations": 1, "daily_violations": 1}

            daily_v = int(row["daily_violations"]) + 1 if row["last_violation_ist_date"] == today_str else 1
            total_v = int(row["total_violations"]) + 1
            cur.execute("""
                UPDATE challenge_violations
                SET total_violations = ?, last_violation_ist_date = ?, daily_violations = ?
                WHERE guild_id = ? AND user_id = ? AND channel_id = ?
            """, (total_v, today_str, daily_v, guild_id, user_id, channel_id))
            self.sqlite_conn.commit()
            return {"total_violations": total_v, "daily_violations": daily_v}

    async def get_user_challenge_violations(self, guild_id: int, user_id: int) -> list[dict]:
        today_str = get_ist_date_str()
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT * FROM challenge_violations WHERE guild_id = $1 AND user_id = $2 ORDER BY total_violations DESC",
                    guild_id, user_id,
                )
                out = []
                for r in rows:
                    d = dict(r)
                    d["daily_violations"] = int(d["daily_violations"]) if d.get("last_violation_ist_date") == today_str else 0
                    out.append(d)
                return out

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute(
                "SELECT * FROM challenge_violations WHERE guild_id = ? AND user_id = ? ORDER BY total_violations DESC",
                (guild_id, user_id),
            )
            out = []
            for r in cur.fetchall():
                d = dict(r)
                d["daily_violations"] = int(d["daily_violations"]) if d.get("last_violation_ist_date") == today_str else 0
                out.append(d)
            return out

    # -------------------- Voice Ranks --------------------

    async def upsert_voice_rank(self, guild_id: int, role_id: int, required_hours: float, badge: str = "🏅"):
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO voice_ranks (guild_id, role_id, required_hours, badge)
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (guild_id, role_id)
                    DO UPDATE SET required_hours = EXCLUDED.required_hours, badge = EXCLUDED.badge
                """, guild_id, role_id, float(required_hours), badge)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("""
                INSERT INTO voice_ranks (guild_id, role_id, required_hours, badge)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(guild_id, role_id)
                DO UPDATE SET required_hours = excluded.required_hours, badge = excluded.badge
            """, (guild_id, role_id, float(required_hours), badge))
            self.sqlite_conn.commit()

    async def remove_voice_rank(self, guild_id: int, role_id: int):
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("DELETE FROM voice_ranks WHERE guild_id = $1 AND role_id = $2", guild_id, role_id)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("DELETE FROM voice_ranks WHERE guild_id = ? AND role_id = ?", (guild_id, role_id))
            self.sqlite_conn.commit()

    async def get_voice_ranks(self, guild_id: int) -> list[dict]:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch("""
                    SELECT role_id, required_hours, badge
                    FROM voice_ranks WHERE guild_id = $1
                    ORDER BY required_hours ASC
                """, guild_id)
                return [dict(r) for r in rows]

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("""
                SELECT role_id, required_hours, badge
                FROM voice_ranks WHERE guild_id = ?
                ORDER BY required_hours ASC
            """, (guild_id,))
            return [dict(r) for r in cur.fetchall()]

    # -------------------- Economy & Role Shop --------------------

    async def get_wallet(self, guild_id: int, user_id: int) -> dict:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO economy_wallets (guild_id, user_id) VALUES ($1, $2) ON CONFLICT (guild_id, user_id) DO NOTHING",
                    guild_id, user_id,
                )
                row = await conn.fetchrow("SELECT * FROM economy_wallets WHERE guild_id = $1 AND user_id = $2", guild_id, user_id)
                return dict(row)

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("INSERT OR IGNORE INTO economy_wallets (guild_id, user_id) VALUES (?, ?)", (guild_id, user_id))
            self.sqlite_conn.commit()
            cur.execute("SELECT * FROM economy_wallets WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
            return dict(cur.fetchone())

    async def add_coins(self, guild_id: int, user_id: int, delta: int) -> int:
        if delta == 0:
            w = await self.get_wallet(guild_id, user_id)
            return int(w["balance"])
        await self.get_wallet(guild_id, user_id)
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("""
                    UPDATE economy_wallets
                    SET balance = GREATEST(0, balance + $1)
                    WHERE guild_id = $2 AND user_id = $3
                    RETURNING balance
                """, int(delta), guild_id, user_id)
                return int(row["balance"])

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("""
                UPDATE economy_wallets
                SET balance = MAX(0, balance + ?)
                WHERE guild_id = ? AND user_id = ?
            """, (int(delta), guild_id, user_id))
            self.sqlite_conn.commit()
            cur.execute("SELECT balance FROM economy_wallets WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
            return int(cur.fetchone()["balance"])

    async def claim_daily_coins_atomic(self, guild_id: int, user_id: int, today_ist: str, reward_amount: int = 100) -> tuple[bool, int, int]:
        await self.get_wallet(guild_id, user_id)
        reward = max(0, int(reward_amount))
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                async with conn.transaction():
                    row = await conn.fetchrow(
                        "SELECT balance, last_daily_ist_date FROM economy_wallets WHERE guild_id = $1 AND user_id = $2 FOR UPDATE",
                        guild_id, user_id,
                    )
                    if row and row["last_daily_ist_date"] == today_ist:
                        return False, int(row["balance"]), reward
                    updated = await conn.fetchrow("""
                        UPDATE economy_wallets
                        SET balance = balance + $1, last_daily_ist_date = $2
                        WHERE guild_id = $3 AND user_id = $4
                        RETURNING balance
                    """, reward, today_ist, guild_id, user_id)
                    return True, int(updated["balance"]), reward

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            cur.execute("SELECT balance, last_daily_ist_date FROM economy_wallets WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
            row = cur.fetchone()
            if row and row["last_daily_ist_date"] == today_ist:
                self.sqlite_conn.commit()
                return False, int(row["balance"]), reward
            cur.execute("""
                UPDATE economy_wallets
                SET balance = balance + ?, last_daily_ist_date = ?
                WHERE guild_id = ? AND user_id = ?
            """, (reward, today_ist, guild_id, user_id))
            cur.execute("SELECT balance FROM economy_wallets WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
            new_bal = int(cur.fetchone()["balance"])
            self.sqlite_conn.commit()
            return True, new_bal, reward

    async def transfer_coins_atomic(self, guild_id: int, sender_id: int, recipient_id: int, amount: int) -> tuple[bool, str, int, int]:
        amt = int(amount)
        if amt <= 0:
            w = await self.get_wallet(guild_id, sender_id)
            return False, "Amount must be positive.", int(w["balance"]), 0
        if sender_id == recipient_id:
            w = await self.get_wallet(guild_id, sender_id)
            return False, "You cannot pay yourself.", int(w["balance"]), int(w["balance"])

        await self.get_wallet(guild_id, sender_id)
        await self.get_wallet(guild_id, recipient_id)

        if self.use_postgres:
            async with self.pool.acquire() as conn:
                async with conn.transaction():
                    sender_row = await conn.fetchrow(
                        "SELECT balance FROM economy_wallets WHERE guild_id = $1 AND user_id = $2 FOR UPDATE",
                        guild_id, sender_id,
                    )
                    rec_row = await conn.fetchrow(
                        "SELECT balance FROM economy_wallets WHERE guild_id = $1 AND user_id = $2 FOR UPDATE",
                        guild_id, recipient_id,
                    )
                    s_bal = int(sender_row["balance"]) if sender_row else 0
                    r_bal = int(rec_row["balance"]) if rec_row else 0
                    if s_bal < amt:
                        return False, f"Insufficient balance! You have **{s_bal:,}** coins.", s_bal, r_bal
                    new_s = await conn.fetchrow(
                        "UPDATE economy_wallets SET balance = balance - $1 WHERE guild_id = $2 AND user_id = $3 RETURNING balance",
                        amt, guild_id, sender_id,
                    )
                    new_r = await conn.fetchrow(
                        "UPDATE economy_wallets SET balance = balance + $1 WHERE guild_id = $2 AND user_id = $3 RETURNING balance",
                        amt, guild_id, recipient_id,
                    )
                    return True, "Transferred", int(new_s["balance"]), int(new_r["balance"])

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            cur.execute("SELECT balance FROM economy_wallets WHERE guild_id = ? AND user_id = ?", (guild_id, sender_id))
            s_bal = int(cur.fetchone()["balance"])
            cur.execute("SELECT balance FROM economy_wallets WHERE guild_id = ? AND user_id = ?", (guild_id, recipient_id))
            r_bal = int(cur.fetchone()["balance"])
            if s_bal < amt:
                self.sqlite_conn.commit()
                return False, f"Insufficient balance! You have **{s_bal:,}** coins.", s_bal, r_bal
            cur.execute("UPDATE economy_wallets SET balance = balance - ? WHERE guild_id = ? AND user_id = ?", (amt, guild_id, sender_id))
            cur.execute("UPDATE economy_wallets SET balance = balance + ? WHERE guild_id = ? AND user_id = ?", (amt, guild_id, recipient_id))
            cur.execute("SELECT balance FROM economy_wallets WHERE guild_id = ? AND user_id = ?", (guild_id, sender_id))
            new_s = int(cur.fetchone()["balance"])
            cur.execute("SELECT balance FROM economy_wallets WHERE guild_id = ? AND user_id = ?", (guild_id, recipient_id))
            new_r = int(cur.fetchone()["balance"])
            self.sqlite_conn.commit()
            return True, "Transferred", new_s, new_r

    async def get_shop_role(self, guild_id: int, role_id: int) -> Optional[dict]:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM shop_roles WHERE guild_id = $1 AND role_id = $2", guild_id, role_id)
                return dict(row) if row else None

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("SELECT * FROM shop_roles WHERE guild_id = ? AND role_id = ?", (guild_id, role_id))
            row = cur.fetchone()
            return dict(row) if row else None

    async def get_shop_roles(self, guild_id: int) -> list[dict]:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM shop_roles WHERE guild_id = $1 ORDER BY price ASC", guild_id)
                return [dict(r) for r in rows]

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("SELECT * FROM shop_roles WHERE guild_id = ? ORDER BY price ASC", (guild_id,))
            return [dict(r) for r in cur.fetchall()]

    async def upsert_shop_role(self, guild_id: int, role_id: int, price: int, duration_days: Optional[int], description: str = ""):
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO shop_roles (guild_id, role_id, price, duration_days, description)
                    VALUES ($1, $2, $3, $4, $5)
                    ON CONFLICT (guild_id, role_id)
                    DO UPDATE SET price = EXCLUDED.price, duration_days = EXCLUDED.duration_days, description = EXCLUDED.description
                """, guild_id, role_id, int(price), duration_days, description)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("""
                INSERT INTO shop_roles (guild_id, role_id, price, duration_days, description)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(guild_id, role_id)
                DO UPDATE SET price = excluded.price, duration_days = excluded.duration_days, description = excluded.description
            """, (guild_id, role_id, int(price), duration_days, description))
            self.sqlite_conn.commit()

    async def remove_shop_role(self, guild_id: int, role_id: int):
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("DELETE FROM shop_roles WHERE guild_id = $1 AND role_id = $2", guild_id, role_id)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("DELETE FROM shop_roles WHERE guild_id = ? AND role_id = ?", (guild_id, role_id))
            self.sqlite_conn.commit()

    async def purchase_shop_role_atomic(self, guild_id: int, user_id: int, role_id: int) -> tuple[bool, str, Optional[dict], int]:
        await self.get_wallet(guild_id, user_id)
        item = await self.get_shop_role(guild_id, role_id)
        if not item:
            w = await self.get_wallet(guild_id, user_id)
            return False, "Role not found in shop.", None, int(w["balance"])

        price = int(item["price"])
        duration_days = item.get("duration_days")
        expires_at = (
            (datetime.datetime.now(UTC) + datetime.timedelta(days=int(duration_days))).timestamp()
            if duration_days
            else None
        )

        if self.use_postgres:
            async with self.pool.acquire() as conn:
                async with conn.transaction():
                    w_row = await conn.fetchrow(
                        "SELECT balance FROM economy_wallets WHERE guild_id = $1 AND user_id = $2 FOR UPDATE",
                        guild_id, user_id,
                    )
                    bal = int(w_row["balance"]) if w_row else 0
                    if bal < price:
                        return False, f"Insufficient coins! You need **{price:,}** coins (balance: **{bal:,}**).", item, bal
                    updated = await conn.fetchrow(
                        "UPDATE economy_wallets SET balance = balance - $1 WHERE guild_id = $2 AND user_id = $3 RETURNING balance",
                        price, guild_id, user_id,
                    )
                    if expires_at is not None:
                        await conn.execute("""
                            INSERT INTO active_role_rentals (guild_id, user_id, role_id, expires_at)
                            VALUES ($1, $2, $3, $4)
                            ON CONFLICT (guild_id, user_id, role_id)
                            DO UPDATE SET expires_at = GREATEST(active_role_rentals.expires_at, EXCLUDED.expires_at) + ($5 * 86400.0)
                        """, guild_id, user_id, role_id, expires_at, int(duration_days))
                    return True, "Purchased", item, int(updated["balance"])

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            cur.execute("SELECT balance FROM economy_wallets WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
            bal = int(cur.fetchone()["balance"])
            if bal < price:
                self.sqlite_conn.commit()
                return False, f"Insufficient coins! You need **{price:,}** coins (balance: **{bal:,}**).", item, bal
            cur.execute("UPDATE economy_wallets SET balance = balance - ? WHERE guild_id = ? AND user_id = ?", (price, guild_id, user_id))
            if expires_at is not None:
                cur.execute("SELECT expires_at FROM active_role_rentals WHERE guild_id = ? AND user_id = ? AND role_id = ?", (guild_id, user_id, role_id))
                existing_r = cur.fetchone()
                now_ts = datetime.datetime.now(UTC).timestamp()
                base_ts = max(now_ts, float(existing_r["expires_at"])) if existing_r else now_ts
                new_exp = base_ts + (int(duration_days) * 86400.0)
                cur.execute("""
                    INSERT INTO active_role_rentals (guild_id, user_id, role_id, expires_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id, role_id)
                    DO UPDATE SET expires_at = excluded.expires_at
                """, (guild_id, user_id, role_id, new_exp))
            cur.execute("SELECT balance FROM economy_wallets WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
            new_bal = int(cur.fetchone()["balance"])
            self.sqlite_conn.commit()
            return True, "Purchased", item, new_bal

    async def reward_study_time(self, guild_id: int, user_id: int, tracked_seconds: int, bucket: str) -> dict:
        if tracked_seconds <= 0:
            return {"study_coins": 0, "goal_bonus": 0, "new_balance": (await self.get_wallet(guild_id, user_id))["balance"]}

        settings = await self.get_guild_settings(guild_id)
        wallet = await self.get_wallet(guild_id, user_id)
        vc_stats = await self.get_user_vc_stats(guild_id, user_id)

        coins_per_hour = max(0, int(settings.get("coins_per_hour", 100)))
        cam_ss_mult = max(1.0, float(settings.get("cam_ss_multiplier", 1.25)))
        mult = cam_ss_mult if bucket in {"cam", "ss", "cam_ss"} else 1.0

        now_ist = get_ist_now()
        for rule in settings.get("custom_economy_rules") or []:
            rtype = rule.get("type")
            rmult = float(rule.get("multiplier", 1.0))
            if rmult <= 1.0:
                continue
            if rtype == "weekend" and now_ist.weekday() in (5, 6):
                mult *= rmult
            elif rtype == "happy_hour":
                sh = int(rule.get("start_hour", 0))
                eh = int(rule.get("end_hour", 23))
                if sh <= eh and (sh <= now_ist.hour <= eh):
                    mult *= rmult
                elif sh > eh and (now_ist.hour >= sh or now_ist.hour <= eh):
                    mult *= rmult

        effective_seconds = float(tracked_seconds) * mult + float(wallet.get("unrewarded_seconds", 0.0))
        earned_coins = 0
        rem_seconds = effective_seconds
        if coins_per_hour > 0 and effective_seconds >= 36.0:
            exact_coins = (effective_seconds / 3600.0) * coins_per_hour
            earned_coins = int(exact_coins)
            if earned_coins > 0:
                rem_seconds = max(0.0, effective_seconds - (earned_coins * 3600.0 / coins_per_hour))

        today_ist = get_ist_date_str()
        goal_seconds = max(0.0, float(settings.get("daily_goal_hours", 2.0))) * 3600.0
        goal_bonus_cfg = max(0, int(settings.get("daily_goal_bonus_coins", 150)))
        goal_bonus_awarded = 0

        unlock_goal = (
            goal_seconds > 0
            and goal_bonus_cfg > 0
            and int(vc_stats.get("daily_seconds", 0)) >= goal_seconds
            and wallet.get("last_goal_bonus_ist_date") != today_ist
        )
        if unlock_goal:
            goal_bonus_awarded = goal_bonus_cfg

        total_delta = earned_coins + goal_bonus_awarded

        if self.use_postgres:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("""
                    UPDATE economy_wallets
                    SET balance = balance + $1,
                        unrewarded_seconds = $2,
                        last_goal_bonus_ist_date = CASE WHEN $3 THEN $4 ELSE last_goal_bonus_ist_date END
                    WHERE guild_id = $5 AND user_id = $6
                    RETURNING balance
                """, total_delta, rem_seconds, unlock_goal, today_ist, guild_id, user_id)
                new_bal = int(row["balance"])
        else:
            async with self._sqlite_lock:
                cur = self.sqlite_conn.cursor()
                if unlock_goal:
                    cur.execute("""
                        UPDATE economy_wallets
                        SET balance = balance + ?, unrewarded_seconds = ?, last_goal_bonus_ist_date = ?
                        WHERE guild_id = ? AND user_id = ?
                    """, (total_delta, rem_seconds, today_ist, guild_id, user_id))
                else:
                    cur.execute("""
                        UPDATE economy_wallets
                        SET balance = balance + ?, unrewarded_seconds = ?
                        WHERE guild_id = ? AND user_id = ?
                    """, (total_delta, rem_seconds, guild_id, user_id))
                self.sqlite_conn.commit()
                cur.execute("SELECT balance FROM economy_wallets WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
                new_bal = int(cur.fetchone()["balance"])

        return {"study_coins": earned_coins, "goal_bonus": goal_bonus_awarded, "new_balance": new_bal}

    async def reward_task_action(self, guild_id: int, user_id: int, action: str) -> int:
        settings = await self.get_guild_settings(guild_id)
        wallet = await self.get_wallet(guild_id, user_id)
        today_ist = get_ist_date_str()

        if action == "create":
            reward = max(0, int(settings.get("task_create_coins", 10)))
            cap = max(0, int(settings.get("task_create_daily_cap", 10)))
            cur_cnt = int(wallet.get("task_create_count_today", 0)) if wallet.get("task_create_date") == today_ist else 0
            if reward <= 0 or cap <= 0 or cur_cnt >= cap:
                if wallet.get("task_create_date") != today_ist:
                    await self._set_task_counter(guild_id, user_id, "create", today_ist, 0)
                return 0
            await self._set_task_counter(guild_id, user_id, "create", today_ist, cur_cnt + 1)
            await self.add_coins(guild_id, user_id, reward)
            return reward

        if action == "complete":
            reward = max(0, int(settings.get("task_complete_coins", 25)))
            cap = max(0, int(settings.get("task_complete_daily_cap", 15)))
            cur_cnt = int(wallet.get("task_complete_count_today", 0)) if wallet.get("task_complete_date") == today_ist else 0
            if reward <= 0 or cap <= 0 or cur_cnt >= cap:
                if wallet.get("task_complete_date") != today_ist:
                    await self._set_task_counter(guild_id, user_id, "complete", today_ist, 0)
                return 0
            await self._set_task_counter(guild_id, user_id, "complete", today_ist, cur_cnt + 1)
            await self.add_coins(guild_id, user_id, reward)
            return reward

        return 0

    async def _set_task_counter(self, guild_id: int, user_id: int, kind: str, date_str: str, count: int):
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                if kind == "create":
                    await conn.execute("""
                        UPDATE economy_wallets SET task_create_date = $1, task_create_count_today = $2
                        WHERE guild_id = $3 AND user_id = $4
                    """, date_str, count, guild_id, user_id)
                else:
                    await conn.execute("""
                        UPDATE economy_wallets SET task_complete_date = $1, task_complete_count_today = $2
                        WHERE guild_id = $3 AND user_id = $4
                    """, date_str, count, guild_id, user_id)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            if kind == "create":
                cur.execute("""
                    UPDATE economy_wallets SET task_create_date = ?, task_create_count_today = ?
                    WHERE guild_id = ? AND user_id = ?
                """, (date_str, count, guild_id, user_id))
            else:
                cur.execute("""
                    UPDATE economy_wallets SET task_complete_date = ?, task_complete_count_today = ?
                    WHERE guild_id = ? AND user_id = ?
                """, (date_str, count, guild_id, user_id))
            self.sqlite_conn.commit()

    async def get_expired_rentals(self, now_ts: float) -> list[dict]:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM active_role_rentals WHERE expires_at <= $1", now_ts)
                return [dict(r) for r in rows]

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("SELECT * FROM active_role_rentals WHERE expires_at <= ?", (now_ts,))
            return [dict(r) for r in cur.fetchall()]

    async def delete_rental(self, guild_id: int, user_id: int, role_id: int):
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    "DELETE FROM active_role_rentals WHERE guild_id = $1 AND user_id = $2 AND role_id = $3",
                    guild_id, user_id, role_id,
                )
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute(
                "DELETE FROM active_role_rentals WHERE guild_id = ? AND user_id = ? AND role_id = ?",
                (guild_id, user_id, role_id),
            )
            self.sqlite_conn.commit()

    # -------------------- TempVoice --------------------

    async def register_temp_voice_room(self, channel_id: int, guild_id: int, owner_id: int):
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO temp_voice_rooms (channel_id, guild_id, owner_id, chat_locked)
                    VALUES ($1, $2, $3, FALSE)
                    ON CONFLICT (channel_id) DO UPDATE SET owner_id = EXCLUDED.owner_id
                """, channel_id, guild_id, owner_id)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("""
                INSERT INTO temp_voice_rooms (channel_id, guild_id, owner_id, chat_locked)
                VALUES (?, ?, ?, 0)
                ON CONFLICT(channel_id) DO UPDATE SET owner_id = excluded.owner_id
            """, (channel_id, guild_id, owner_id))
            self.sqlite_conn.commit()

    async def get_temp_voice_room(self, channel_id: int) -> Optional[dict]:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM temp_voice_rooms WHERE channel_id = $1", channel_id)
                return dict(row) if row else None

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("SELECT * FROM temp_voice_rooms WHERE channel_id = ?", (channel_id,))
            row = cur.fetchone()
            return dict(row) if row else None

    async def set_temp_voice_chat_locked(self, channel_id: int, locked: bool):
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("UPDATE temp_voice_rooms SET chat_locked = $1 WHERE channel_id = $2", locked, channel_id)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("UPDATE temp_voice_rooms SET chat_locked = ? WHERE channel_id = ?", (int(locked), channel_id))
            self.sqlite_conn.commit()

    async def delete_temp_voice_room(self, channel_id: int):
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("DELETE FROM temp_voice_rooms WHERE channel_id = $1", channel_id)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("DELETE FROM temp_voice_rooms WHERE channel_id = ?", (channel_id,))
            self.sqlite_conn.commit()

    async def get_all_temp_voice_rooms(self) -> list[dict]:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM temp_voice_rooms")
                return [dict(r) for r in rows]

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("SELECT * FROM temp_voice_rooms")
            return [dict(r) for r in cur.fetchall()]

    # -------------------- Tasks --------------------

    async def add_task(self, guild_id: int, user_id: int, title: str, due_text: str = "") -> int:
        now_ts = datetime.datetime.now(UTC).timestamp()
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("""
                    INSERT INTO user_tasks (guild_id, user_id, title, due_text, completed, reward_paid, created_at)
                    VALUES ($1, $2, $3, $4, FALSE, FALSE, $5)
                    RETURNING id
                """, guild_id, user_id, title, due_text, now_ts)
                return int(row["id"])

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("""
                INSERT INTO user_tasks (guild_id, user_id, title, due_text, completed, reward_paid, created_at)
                VALUES (?, ?, ?, ?, 0, 0, ?)
            """, (guild_id, user_id, title, due_text, now_ts))
            self.sqlite_conn.commit()
            return int(cur.lastrowid)

    async def get_tasks(self, guild_id: int, user_id: int) -> list[dict]:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch("""
                    SELECT * FROM user_tasks
                    WHERE guild_id = $1 AND user_id = $2
                    ORDER BY completed ASC, id ASC
                """, guild_id, user_id)
                return [dict(r) for r in rows]

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("""
                SELECT * FROM user_tasks
                WHERE guild_id = ? AND user_id = ?
                ORDER BY completed ASC, id ASC
            """, (guild_id, user_id))
            return [dict(r) for r in cur.fetchall()]

    async def complete_task(self, guild_id: int, user_id: int, task_id: int) -> tuple[bool, Optional[dict], bool]:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT * FROM user_tasks WHERE id = $1 AND guild_id = $2 AND user_id = $3",
                    task_id, guild_id, user_id,
                )
                if not row:
                    return False, None, False
                first_completion = not bool(row["reward_paid"])
                await conn.execute(
                    "UPDATE user_tasks SET completed = TRUE, reward_paid = TRUE WHERE id = $1 AND guild_id = $2 AND user_id = $3",
                    task_id, guild_id, user_id,
                )
                return True, dict(row), first_completion

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute(
                "SELECT * FROM user_tasks WHERE id = ? AND guild_id = ? AND user_id = ?",
                (task_id, guild_id, user_id),
            )
            row = cur.fetchone()
            if not row:
                return False, None, False
            first_completion = not bool(row["reward_paid"])
            cur.execute(
                "UPDATE user_tasks SET completed = 1, reward_paid = 1 WHERE id = ? AND guild_id = ? AND user_id = ?",
                (task_id, guild_id, user_id),
            )
            self.sqlite_conn.commit()
            return True, dict(row), first_completion

    async def delete_task(self, guild_id: int, user_id: int, task_id: int) -> bool:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                res = await conn.execute(
                    "DELETE FROM user_tasks WHERE id = $1 AND guild_id = $2 AND user_id = $3",
                    task_id, guild_id, user_id,
                )
                return int(res.split()[-1]) > 0

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute(
                "DELETE FROM user_tasks WHERE id = ? AND guild_id = ? AND user_id = ?",
                (task_id, guild_id, user_id),
            )
            ok = cur.rowcount > 0
            self.sqlite_conn.commit()
            return ok

    async def clear_completed_tasks(self, guild_id: int, user_id: int) -> int:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                res = await conn.execute(
                    "DELETE FROM user_tasks WHERE guild_id = $1 AND user_id = $2 AND completed = TRUE",
                    guild_id, user_id,
                )
                return int(res.split()[-1])

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute(
                "DELETE FROM user_tasks WHERE guild_id = ? AND user_id = ? AND completed = 1",
                (guild_id, user_id),
            )
            cnt = cur.rowcount
            self.sqlite_conn.commit()
            return cnt

    # -------------------- Focus Diaries --------------------

    async def get_user_diary(self, guild_id: int, user_id: int) -> Optional[dict]:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM user_diaries WHERE guild_id = $1 AND user_id = $2", guild_id, user_id)
                return dict(row) if row else None

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("SELECT * FROM user_diaries WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
            row = cur.fetchone()
            return dict(row) if row else None

    async def upsert_user_diary(self, guild_id: int, user_id: int, thread_id: int):
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO user_diaries (guild_id, user_id, thread_id, entry_count, diary_streak, last_entry_date)
                    VALUES ($1, $2, $3, 0, 0, '')
                    ON CONFLICT (guild_id, user_id) DO UPDATE SET thread_id = EXCLUDED.thread_id
                """, guild_id, user_id, thread_id)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("""
                INSERT INTO user_diaries (guild_id, user_id, thread_id, entry_count, diary_streak, last_entry_date)
                VALUES (?, ?, ?, 0, 0, '')
                ON CONFLICT(guild_id, user_id) DO UPDATE SET thread_id = excluded.thread_id
            """, (guild_id, user_id, thread_id))
            self.sqlite_conn.commit()

    async def record_diary_entry(self, guild_id: int, user_id: int, ist_date: str, reward_coins: int) -> dict:
        diary = await self.get_user_diary(guild_id, user_id)
        if not diary:
            return {"entry_count": 0, "diary_streak": 0, "coins_awarded": 0}

        yesterday_ist = (get_ist_now() - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        first_today = diary.get("last_entry_date") != ist_date
        new_count = int(diary.get("entry_count", 0)) + 1
        new_streak = int(diary.get("diary_streak", 0))
        coins_awarded = 0

        if first_today:
            if diary.get("last_entry_date") == yesterday_ist:
                new_streak += 1
            else:
                new_streak = 1
            coins_awarded = max(0, int(reward_coins))

        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("""
                    UPDATE user_diaries
                    SET entry_count = $1, diary_streak = $2, last_entry_date = $3
                    WHERE guild_id = $4 AND user_id = $5
                """, new_count, new_streak, ist_date, guild_id, user_id)
        else:
            async with self._sqlite_lock:
                cur = self.sqlite_conn.cursor()
                cur.execute("""
                    UPDATE user_diaries
                    SET entry_count = ?, diary_streak = ?, last_entry_date = ?
                    WHERE guild_id = ? AND user_id = ?
                """, (new_count, new_streak, ist_date, guild_id, user_id))
                self.sqlite_conn.commit()

        if coins_awarded > 0:
            await self.add_coins(guild_id, user_id, coins_awarded)

        return {"entry_count": new_count, "diary_streak": new_streak, "coins_awarded": coins_awarded}

    async def get_all_diaries_for_guild(self, guild_id: int) -> list[dict]:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM user_diaries WHERE guild_id = $1", guild_id)
                return [dict(r) for r in rows]

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("SELECT * FROM user_diaries WHERE guild_id = ?", (guild_id,))
            return [dict(r) for r in cur.fetchall()]

    # -------------------- Custom Embeds & Info-Hubs --------------------

    async def upsert_saved_embed(
        self,
        guild_id: int,
        preset_name: str,
        embeds_list: list[dict],
        buttons_list: list[dict],
        outside_text: str = "",
        posted_channel_id: Optional[int] = None,
        posted_message_id: Optional[int] = None,
    ):
        key = preset_name.strip().lower()
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO saved_embeds (guild_id, preset_name, embeds_json, buttons_json, outside_text, posted_channel_id, posted_message_id)
                    VALUES ($1, $2, $3::jsonb, $4::jsonb, $5, $6, $7)
                    ON CONFLICT (guild_id, preset_name)
                    DO UPDATE SET embeds_json = EXCLUDED.embeds_json,
                                  buttons_json = EXCLUDED.buttons_json,
                                  outside_text = EXCLUDED.outside_text,
                                  posted_channel_id = COALESCE(EXCLUDED.posted_channel_id, saved_embeds.posted_channel_id),
                                  posted_message_id = COALESCE(EXCLUDED.posted_message_id, saved_embeds.posted_message_id)
                """, guild_id, key, json.dumps(embeds_list), json.dumps(buttons_list), outside_text, posted_channel_id, posted_message_id)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("SELECT posted_channel_id, posted_message_id FROM saved_embeds WHERE guild_id = ? AND preset_name = ?", (guild_id, key))
            existing = cur.fetchone()
            ch_id = posted_channel_id if posted_channel_id is not None else (existing["posted_channel_id"] if existing else None)
            msg_id = posted_message_id if posted_message_id is not None else (existing["posted_message_id"] if existing else None)
            cur.execute("""
                INSERT INTO saved_embeds (guild_id, preset_name, embeds_json, buttons_json, outside_text, posted_channel_id, posted_message_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(guild_id, preset_name)
                DO UPDATE SET embeds_json = excluded.embeds_json,
                              buttons_json = excluded.buttons_json,
                              outside_text = excluded.outside_text,
                              posted_channel_id = excluded.posted_channel_id,
                              posted_message_id = excluded.posted_message_id
            """, (guild_id, key, json.dumps(embeds_list), json.dumps(buttons_list), outside_text, ch_id, msg_id))
            self.sqlite_conn.commit()

    async def get_saved_embed(self, guild_id: int, preset_name: str) -> Optional[dict]:
        key = preset_name.strip().lower()
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM saved_embeds WHERE guild_id = $1 AND preset_name = $2", guild_id, key)
                if not row:
                    return None
                d = dict(row)
                if isinstance(d.get("embeds_json"), str):
                    d["embeds_json"] = json.loads(d["embeds_json"])
                if isinstance(d.get("buttons_json"), str):
                    d["buttons_json"] = json.loads(d["buttons_json"])
                return d

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("SELECT * FROM saved_embeds WHERE guild_id = ? AND preset_name = ?", (guild_id, key))
            row = cur.fetchone()
            if not row:
                return None
            d = dict(row)
            d["embeds_json"] = json.loads(d.get("embeds_json") or "[]")
            d["buttons_json"] = json.loads(d.get("buttons_json") or "[]")
            return d

    async def list_saved_embeds(self, guild_id: int) -> list[dict]:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM saved_embeds WHERE guild_id = $1 ORDER BY preset_name ASC", guild_id)
                out = []
                for r in rows:
                    d = dict(r)
                    if isinstance(d.get("embeds_json"), str):
                        d["embeds_json"] = json.loads(d["embeds_json"])
                    if isinstance(d.get("buttons_json"), str):
                        d["buttons_json"] = json.loads(d["buttons_json"])
                    out.append(d)
                return out

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("SELECT * FROM saved_embeds WHERE guild_id = ? ORDER BY preset_name ASC", (guild_id,))
            out = []
            for r in cur.fetchall():
                d = dict(r)
                d["embeds_json"] = json.loads(d.get("embeds_json") or "[]")
                d["buttons_json"] = json.loads(d.get("buttons_json") or "[]")
                out.append(d)
            return out

    async def delete_saved_embed(self, guild_id: int, preset_name: str) -> bool:
        key = preset_name.strip().lower()
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                res = await conn.execute("DELETE FROM saved_embeds WHERE guild_id = $1 AND preset_name = $2", guild_id, key)
                return int(res.split()[-1]) > 0

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("DELETE FROM saved_embeds WHERE guild_id = ? AND preset_name = ?", (guild_id, key))
            ok = cur.rowcount > 0
            self.sqlite_conn.commit()
            return ok

    # -------------------- Reaction Role Panels --------------------

    async def upsert_role_panel(
        self,
        guild_id: int,
        panel_name: str,
        title: str,
        description: str,
        color: int,
        single_choice: bool,
        items_list: list[dict],
        channel_id: Optional[int] = None,
        message_id: Optional[int] = None,
    ):
        key = panel_name.strip().lower()
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO role_panels (guild_id, panel_name, title, description, color, single_choice, items_json, channel_id, message_id)
                    VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8, $9)
                    ON CONFLICT (guild_id, panel_name)
                    DO UPDATE SET title = EXCLUDED.title,
                                  description = EXCLUDED.description,
                                  color = EXCLUDED.color,
                                  single_choice = EXCLUDED.single_choice,
                                  items_json = EXCLUDED.items_json,
                                  channel_id = COALESCE(EXCLUDED.channel_id, role_panels.channel_id),
                                  message_id = COALESCE(EXCLUDED.message_id, role_panels.message_id)
                """, guild_id, key, title, description, color, single_choice, json.dumps(items_list), channel_id, message_id)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("SELECT channel_id, message_id FROM role_panels WHERE guild_id = ? AND panel_name = ?", (guild_id, key))
            existing = cur.fetchone()
            ch_id = channel_id if channel_id is not None else (existing["channel_id"] if existing else None)
            msg_id = message_id if message_id is not None else (existing["message_id"] if existing else None)
            cur.execute("""
                INSERT INTO role_panels (guild_id, panel_name, title, description, color, single_choice, items_json, channel_id, message_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(guild_id, panel_name)
                DO UPDATE SET title = excluded.title,
                              description = excluded.description,
                              color = excluded.color,
                              single_choice = excluded.single_choice,
                              items_json = excluded.items_json,
                              channel_id = excluded.channel_id,
                              message_id = excluded.message_id
            """, (guild_id, key, title, description, color, int(single_choice), json.dumps(items_list), ch_id, msg_id))
            self.sqlite_conn.commit()

    async def get_role_panel(self, guild_id: int, panel_name: str) -> Optional[dict]:
        key = panel_name.strip().lower()
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM role_panels WHERE guild_id = $1 AND panel_name = $2", guild_id, key)
                if not row:
                    return None
                d = dict(row)
                if isinstance(d.get("items_json"), str):
                    d["items_json"] = json.loads(d["items_json"])
                d["single_choice"] = bool(d.get("single_choice"))
                return d

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("SELECT * FROM role_panels WHERE guild_id = ? AND panel_name = ?", (guild_id, key))
            row = cur.fetchone()
            if not row:
                return None
            d = dict(row)
            d["items_json"] = json.loads(d.get("items_json") or "[]")
            d["single_choice"] = bool(d.get("single_choice"))
            return d

    async def list_role_panels(self, guild_id: int) -> list[dict]:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM role_panels WHERE guild_id = $1 ORDER BY panel_name ASC", guild_id)
                out = []
                for r in rows:
                    d = dict(r)
                    if isinstance(d.get("items_json"), str):
                        d["items_json"] = json.loads(d["items_json"])
                    d["single_choice"] = bool(d.get("single_choice"))
                    out.append(d)
                return out

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("SELECT * FROM role_panels WHERE guild_id = ? ORDER BY panel_name ASC", (guild_id,))
            out = []
            for r in cur.fetchall():
                d = dict(r)
                d["items_json"] = json.loads(d.get("items_json") or "[]")
                d["single_choice"] = bool(d.get("single_choice"))
                out.append(d)
            return out

    # -------------------- ModMail Tickets --------------------

    async def upsert_modmail_ticket(self, guild_id: int, user_id: int, thread_id: int, status: str = "open"):
        now_ts = datetime.datetime.now(UTC).timestamp()
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO modmail_tickets (guild_id, user_id, thread_id, status, created_at)
                    VALUES ($1, $2, $3, $4, $5)
                    ON CONFLICT (guild_id, user_id)
                    DO UPDATE SET thread_id = EXCLUDED.thread_id, status = EXCLUDED.status, created_at = EXCLUDED.created_at
                """, guild_id, user_id, thread_id, status, now_ts)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("""
                INSERT INTO modmail_tickets (guild_id, user_id, thread_id, status, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id)
                DO UPDATE SET thread_id = excluded.thread_id, status = excluded.status, created_at = excluded.created_at
            """, (guild_id, user_id, thread_id, status, now_ts))
            self.sqlite_conn.commit()

    async def get_open_ticket_by_user(self, user_id: int) -> Optional[dict]:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT * FROM modmail_tickets WHERE user_id = $1 AND status = 'open' ORDER BY created_at DESC LIMIT 1",
                    user_id,
                )
                return dict(row) if row else None

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute(
                "SELECT * FROM modmail_tickets WHERE user_id = ? AND status = 'open' ORDER BY created_at DESC LIMIT 1",
                (user_id,),
            )
            row = cur.fetchone()
            return dict(row) if row else None

    async def get_ticket_by_thread(self, thread_id: int) -> Optional[dict]:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM modmail_tickets WHERE thread_id = $1", thread_id)
                return dict(row) if row else None

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("SELECT * FROM modmail_tickets WHERE thread_id = ?", (thread_id,))
            row = cur.fetchone()
            return dict(row) if row else None

    async def close_modmail_ticket(self, guild_id: int, user_id: int):
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    "UPDATE modmail_tickets SET status = 'closed' WHERE guild_id = $1 AND user_id = $2",
                    guild_id, user_id,
                )
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute(
                "UPDATE modmail_tickets SET status = 'closed' WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
            self.sqlite_conn.commit()

    # -------------------- Pomodoro Preferences --------------------

    async def get_pomodoro_mentions_enabled(self, guild_id: int, user_id: int) -> bool:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT mentions_enabled FROM pomodoro_user_prefs WHERE guild_id = $1 AND user_id = $2",
                    guild_id, user_id,
                )
                return bool(row["mentions_enabled"]) if row else True

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute(
                "SELECT mentions_enabled FROM pomodoro_user_prefs WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
            row = cur.fetchone()
            return bool(row["mentions_enabled"]) if row else True

    async def toggle_pomodoro_mentions(self, guild_id: int, user_id: int) -> bool:
        current = await self.get_pomodoro_mentions_enabled(guild_id, user_id)
        new_val = not current
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO pomodoro_user_prefs (guild_id, user_id, mentions_enabled)
                    VALUES ($1, $2, $3)
                    ON CONFLICT (guild_id, user_id) DO UPDATE SET mentions_enabled = EXCLUDED.mentions_enabled
                """, guild_id, user_id, new_val)
            return new_val

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("""
                INSERT INTO pomodoro_user_prefs (guild_id, user_id, mentions_enabled)
                VALUES (?, ?, ?)
                ON CONFLICT(guild_id, user_id) DO UPDATE SET mentions_enabled = excluded.mentions_enabled
            """, (guild_id, user_id, int(new_val)))
            self.sqlite_conn.commit()
            return new_val

    # -------------------- Quests & Study Buddies --------------------

    async def get_user_quests_state(self, guild_id: int, user_id: int) -> dict:
        today = get_ist_date_str()
        week = get_ist_week_str()
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO user_quests (guild_id, user_id, daily_date, weekly_key)
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (guild_id, user_id) DO NOTHING
                """, guild_id, user_id, today, week)
                row = await conn.fetchrow("SELECT * FROM user_quests WHERE guild_id = $1 AND user_id = $2", guild_id, user_id)
                d = dict(row)
                if isinstance(d.get("daily_claimed_json"), str):
                    d["daily_claimed_json"] = json.loads(d["daily_claimed_json"])
                if isinstance(d.get("weekly_claimed_json"), str):
                    d["weekly_claimed_json"] = json.loads(d["weekly_claimed_json"])
        else:
            async with self._sqlite_lock:
                cur = self.sqlite_conn.cursor()
                cur.execute(
                    "INSERT OR IGNORE INTO user_quests (guild_id, user_id, daily_date, weekly_key) VALUES (?, ?, ?, ?)",
                    (guild_id, user_id, today, week),
                )
                self.sqlite_conn.commit()
                cur.execute("SELECT * FROM user_quests WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
                d = dict(cur.fetchone())
                d["daily_claimed_json"] = json.loads(d.get("daily_claimed_json") or "[]")
                d["weekly_claimed_json"] = json.loads(d.get("weekly_claimed_json") or "[]")

        if d["daily_date"] != today:
            d["daily_date"] = today
            d["daily_claimed_json"] = []
        if d["weekly_key"] != week:
            d["weekly_key"] = week
            d["weekly_claimed_json"] = []
        return d

    async def save_user_quests_state(self, guild_id: int, user_id: int, state: dict):
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute("""
                    UPDATE user_quests
                    SET daily_date = $1, daily_claimed_json = $2::jsonb, weekly_key = $3, weekly_claimed_json = $4::jsonb
                    WHERE guild_id = $5 AND user_id = $6
                """, state["daily_date"], json.dumps(state["daily_claimed_json"]), state["weekly_key"], json.dumps(state["weekly_claimed_json"]), guild_id, user_id)
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("""
                UPDATE user_quests
                SET daily_date = ?, daily_claimed_json = ?, weekly_key = ?, weekly_claimed_json = ?
                WHERE guild_id = ? AND user_id = ?
            """, (state["daily_date"], json.dumps(state["daily_claimed_json"]), state["weekly_key"], json.dumps(state["weekly_claimed_json"]), guild_id, user_id))
            self.sqlite_conn.commit()

    async def get_buddy_pair(self, guild_id: int, user_id: int) -> Optional[dict]:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT * FROM study_buddies WHERE guild_id = $1 AND (user_a = $2 OR user_b = $2)",
                    guild_id, user_id,
                )
                return dict(row) if row else None

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute(
                "SELECT * FROM study_buddies WHERE guild_id = ? AND (user_a = ? OR user_b = ?)",
                (guild_id, user_id, user_id),
            )
            row = cur.fetchone()
            return dict(row) if row else None

    async def set_buddy_pair(self, guild_id: int, user_a: int, user_b: int):
        u1, u2 = min(user_a, user_b), max(user_a, user_b)
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    "DELETE FROM study_buddies WHERE guild_id = $1 AND (user_a = $2 OR user_b = $2 OR user_a = $3 OR user_b = $3)",
                    guild_id, u1, u2, u1, u2,
                )
                await conn.execute(
                    "INSERT INTO study_buddies (guild_id, user_a, user_b) VALUES ($1, $2, $3)",
                    guild_id, u1, u2,
                )
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute(
                "DELETE FROM study_buddies WHERE guild_id = ? AND (user_a = ? OR user_b = ? OR user_a = ? OR user_b = ?)",
                (guild_id, u1, u2, u1, u2),
            )
            cur.execute("INSERT INTO study_buddies (guild_id, user_a, user_b) VALUES (?, ?, ?)", (guild_id, u1, u2))
            self.sqlite_conn.commit()

    async def remove_buddy_pair(self, guild_id: int, user_id: int) -> bool:
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                res = await conn.execute(
                    "DELETE FROM study_buddies WHERE guild_id = $1 AND (user_a = $2 OR user_b = $2)",
                    guild_id, user_id,
                )
                return int(res.split()[-1]) > 0

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute("DELETE FROM study_buddies WHERE guild_id = ? AND (user_a = ? OR user_b = ?)", (guild_id, user_id, user_id))
            ok = cur.rowcount > 0
            self.sqlite_conn.commit()
            return ok

    async def update_buddy_streak(self, guild_id: int, user_a: int, coop_streak: int, last_coop_date: str):
        if self.use_postgres:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    "UPDATE study_buddies SET coop_streak = $1, last_coop_date = $2 WHERE guild_id = $3 AND user_a = $4",
                    coop_streak, last_coop_date, guild_id, user_a,
                )
            return

        async with self._sqlite_lock:
            cur = self.sqlite_conn.cursor()
            cur.execute(
                "UPDATE study_buddies SET coop_streak = ?, last_coop_date = ? WHERE guild_id = ? AND user_a = ?",
                (coop_streak, last_coop_date, guild_id, user_a),
            )
            self.sqlite_conn.commit()


db = CloudDatabaseManager()


# ==============================================================================
# SECTION 3: KEEP-ALIVE WEB SERVER (FOR RENDER / UPTIME MONITORS)
# ==============================================================================

class KeepAliveHandler(http.server.BaseHTTPRequestHandler):
    def do_HEAD(self):
        payload = {
            "status": "online",
            "storage": "PostgreSQL Cloud" if db.use_postgres else "SQLite Fallback",
            "fallback_reason": db.fallback_reason,
            "ist_time": get_ist_now().strftime("%Y-%m-%d %H:%M:%S IST"),
        }
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # pragma: no cover
        return


def start_keep_alive_server():
    port = int(os.environ.get("PORT", "8080"))
    try:
        server = socketserver.ThreadingTCPServer(("0.0.0.0", port), KeepAliveHandler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        print(f"[KeepAlive] HTTP server listening on port {port}.")
    except Exception as exc:
        print(f"[KeepAlive WARNING] Could not bind port {port}: {exc}")


# ==============================================================================
# SECTION 4: SHARED AUDIT, RANK & STREAK HELPERS
# ==============================================================================

async def send_audit_log(
    guild: discord.Guild,
    title: str,
    description: str,
    color: int = 0x5865F2,
    fields: Optional[list[tuple[str, str, bool]]] = None,
):
    settings = await db.get_guild_settings(guild.id)
    ch_id = settings.get("audit_channel_id")
    if not ch_id:
        return
    channel = guild.get_channel(int(ch_id))
    if not isinstance(channel, discord.TextChannel):
        return
    embed = discord.Embed(title=title, description=description, color=color, timestamp=datetime.datetime.now(UTC))
    for fname, fval, finline in (fields or []):
        embed.add_field(name=fname, value=fval, inline=finline)
    try:
        await channel.send(embed=embed)
    except discord.HTTPException:
        pass


def compute_rank_standing(total_seconds: int, tiers: list[dict]) -> tuple[Optional[dict], Optional[dict], float]:
    hours = max(0.0, float(total_seconds) / 3600.0)
    current_tier: Optional[dict] = None
    next_tier: Optional[dict] = None
    for t in tiers:
        if hours >= float(t["required_hours"]):
            current_tier = t
        elif next_tier is None:
            next_tier = t
    return current_tier, next_tier, hours


async def evaluate_member_rank(guild: discord.Guild, member: discord.Member, total_seconds: int):
    tiers = await db.get_voice_ranks(guild.id)
    if not tiers:
        return
    me = guild.me
    if not me or not me.guild_permissions.manage_roles:
        return

    current_tier, _, _ = compute_rank_standing(total_seconds, tiers)
    target_role_id = int(current_tier["role_id"]) if current_tier else None
    managed_role_ids = {int(t["role_id"]) for t in tiers}

    current_member_rank_ids = {r.id for r in member.roles if r.id in managed_role_ids}
    expected_ids = {target_role_id} if target_role_id is not None else set()
    if current_member_rank_ids == expected_ids:
        return

    for rid in managed_role_ids:
        role = guild.get_role(rid)
        if not role or role.managed or me.top_role <= role:
            continue
        if rid == target_role_id:
            if role not in member.roles:
                try:
                    await member.add_roles(role, reason="Voice Rank unlocked")
                except discord.HTTPException:
                    pass
        else:
            if role in member.roles:
                try:
                    await member.remove_roles(role, reason="Voice Rank updated to higher tier")
                except discord.HTTPException:
                    pass


async def evaluate_user_streak(guild: discord.Guild, member: discord.Member, daily_seconds: int):
    settings = await db.get_guild_settings(guild.id)
    min_secs = int(settings.get("streak_min_minutes", 30)) * 60
    if daily_seconds < min_secs:
        return

    today = get_ist_date_str()
    yesterday = (get_ist_now() - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    two_days_ago = (get_ist_now() - datetime.timedelta(days=2)).strftime("%Y-%m-%d")
    streak_data = await db.get_user_streak(guild.id, member.id)
    freezes = int(streak_data.get("freeze_count", 0))

    if streak_data["last_completed_date"] == today:
        return

    if streak_data["last_completed_date"] == yesterday:
        new_streak = streak_data["current_streak"] + 1
    elif streak_data["last_completed_date"] == two_days_ago and freezes > 0 and streak_data["current_streak"] > 0:
        freezes -= 1
        new_streak = streak_data["current_streak"] + 1
    else:
        new_streak = 1

    new_longest = max(streak_data["longest_streak"], new_streak)
    await db.update_user_streak(guild.id, member.id, new_streak, new_longest, today, freeze_count=freezes)

    for rule in settings.get("custom_economy_rules") or []:
        if rule.get("type") == "streak_milestone" and int(rule.get("days", 0)) == new_streak:
            bonus = int(rule.get("bonus", 0))
            if bonus > 0:
                await db.add_coins(guild.id, member.id, bonus)

    buddy_pair = await db.get_buddy_pair(guild.id, member.id)
    if buddy_pair and buddy_pair.get("last_coop_date") != today:
        partner_id = buddy_pair["user_b"] if buddy_pair["user_a"] == member.id else buddy_pair["user_a"]
        partner_streak = await db.get_user_streak(guild.id, partner_id)
        if partner_streak.get("last_completed_date") == today:
            new_coop = int(buddy_pair.get("coop_streak", 0)) + 1 if buddy_pair.get("last_coop_date") == yesterday else 1
            await db.update_buddy_streak(guild.id, buddy_pair["user_a"], new_coop, today)
            await db.add_coins(guild.id, member.id, 75)
            await db.add_coins(guild.id, partner_id, 75)

    role_id = settings.get("streak_role_id")
    if role_id:
        role = guild.get_role(int(role_id))
        if role and role not in member.roles:
            try:
                await member.add_roles(role, reason=f"Daily study goal reached ({new_streak}-day streak)")
            except discord.HTTPException:
                pass


# ==============================================================================
# SECTION 5: VC TRACKER, LEADERBOARD, STATS & CHALLENGE VCS COG
# ==============================================================================

class LeaderboardExplorerView(discord.ui.View):
    def __init__(
        self,
        bot: commands.Bot,
        guild_id: int,
        timeframe: str,
        bucket: str,
        custom_period: Optional[str] = None,
        page: int = 0,
        per_page: int = 10,
        total_pages: int = 1,
        requester_id: Optional[int] = None,
    ):
        super().__init__(timeout=180)
        self.bot = bot
        self.guild_id = guild_id
        self.timeframe = timeframe
        self.bucket = bucket
        self.custom_period = custom_period
        self.page = max(0, int(page))
        self.per_page = max(1, int(per_page))
        self.total_pages = max(1, int(total_pages))
        self.requester_id = requester_id
        self._sync_styles()

    def _sync_styles(self):
        self.daily_btn.style = discord.ButtonStyle.success if (self.timeframe == "daily" and not self.custom_period) else discord.ButtonStyle.secondary
        self.weekly_btn.style = discord.ButtonStyle.success if (self.timeframe == "weekly" and not self.custom_period) else discord.ButtonStyle.secondary
        self.monthly_btn.style = discord.ButtonStyle.success if (self.timeframe == "monthly" and not self.custom_period) else discord.ButtonStyle.secondary
        self.alltime_btn.style = discord.ButtonStyle.success if (self.timeframe == "all_time" and not self.custom_period) else discord.ButtonStyle.secondary
        self.custom_btn.style = discord.ButtonStyle.success if bool(self.custom_period) else discord.ButtonStyle.primary
        self.prev_btn.disabled = self.page <= 0
        self.next_btn.disabled = self.page >= (self.total_pages - 1)

    async def _rerender(self, interaction: discord.Interaction):
        if not interaction.guild:
            return
        cog: Optional[VCTrackerCog] = self.bot.get_cog("VC Tracker & Challenges")
        if not cog:
            return
        embed, total_pages = await cog.build_leaderboard_embed(
            interaction.guild,
            self.timeframe,
            self.bucket,
            custom_period=self.custom_period,
            page=self.page,
            per_page=self.per_page,
            requester_id=self.requester_id or interaction.user.id,
        )
        self.total_pages = max(1, total_pages)
        self.page = min(self.page, self.total_pages - 1)
        self._sync_styles()
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.select(
        placeholder="Rank by accountability mode...",
        options=[
            discord.SelectOption(label="All Modes Combined", value="all", emoji="🏆"),
            discord.SelectOption(label="Plain VC", value="plain", emoji="🎧"),
            discord.SelectOption(label="Cam Only", value="cam", emoji="📹"),
            discord.SelectOption(label="Screen Share Only", value="ss", emoji="🖥️"),
            discord.SelectOption(label="Cam + Screen Share", value="cam_ss", emoji="🎥"),
        ],
        row=0,
    )
    async def mode_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        self.bucket = select.values[0]
        self.page = 0
        await self._rerender(interaction)

    @discord.ui.button(label="Daily", style=discord.ButtonStyle.secondary, row=1)
    async def daily_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.timeframe = "daily"
        self.custom_period = None
        self.page = 0
        await self._rerender(interaction)

    @discord.ui.button(label="Weekly", style=discord.ButtonStyle.secondary, row=1)
    async def weekly_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.timeframe = "weekly"
        self.custom_period = None
        self.page = 0
        await self._rerender(interaction)

    @discord.ui.button(label="Monthly", style=discord.ButtonStyle.secondary, row=1)
    async def monthly_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.timeframe = "monthly"
        self.custom_period = None
        self.page = 0
        await self._rerender(interaction)

    @discord.ui.button(label="All-Time", style=discord.ButtonStyle.secondary, row=1)
    async def alltime_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.timeframe = "all_time"
        self.custom_period = None
        self.page = 0
        await self._rerender(interaction)

    @discord.ui.button(label="◀ Previous", style=discord.ButtonStyle.secondary, row=2)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.page > 0:
            self.page -= 1
        await self._rerender(interaction)

    @discord.ui.button(label="Next ▶", style=discord.ButtonStyle.secondary, row=2)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.page < self.total_pages - 1:
            self.page += 1
        await self._rerender(interaction)

    @discord.ui.button(label="📅 Custom Form", style=discord.ButtonStyle.primary, row=2)
    async def custom_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(CustomPeriodModal(self.bot, self, mode="leaderboard"))


class StatsExplorerView(discord.ui.View):
    def __init__(self, bot: commands.Bot, guild_id: int, target_id: int, custom_period: Optional[str]):
        super().__init__(timeout=180)
        self.bot = bot
        self.guild_id = guild_id
        self.target_id = target_id
        self.custom_period = custom_period
        self.custom_btn.style = discord.ButtonStyle.success if bool(self.custom_period) else discord.ButtonStyle.primary

    @discord.ui.button(label="Overview", style=discord.ButtonStyle.secondary)
    async def overview_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.guild:
            return
        self.custom_period = None
        self.custom_btn.style = discord.ButtonStyle.primary
        cog: Optional[VCTrackerCog] = self.bot.get_cog("VC Tracker & Challenges")
        member = interaction.guild.get_member(self.target_id)
        if not cog or not member:
            return
        embed = await cog.build_stats_embed(interaction.guild, member, custom_period=None)
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="📅 Custom Form", style=discord.ButtonStyle.primary)
    async def custom_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(CustomPeriodModal(self.bot, self, mode="stats"))


class CustomPeriodModal(discord.ui.Modal, title="Custom Date / Week / Month Form"):
    period_input = discord.ui.TextInput(
        label="Enter Date, Week, Month, or Range (IST)",
        placeholder="e.g. yesterday, last week, last month, 2026-12-05, 2026-W49, 2026-11",
        max_length=60,
        required=True,
    )

    def __init__(self, bot: commands.Bot, parent_view, mode: str):
        super().__init__()
        self.bot = bot
        self.parent_view = parent_view
        self.mode = mode
        if getattr(parent_view, "custom_period", None):
            self.period_input.default = parent_view.custom_period

    async def on_submit(self, interaction: discord.Interaction):
        if not interaction.guild:
            return
        raw = self.period_input.value.strip()
        try:
            resolve_custom_ist_period(raw)
        except ValueError as exc:
            return await interaction.response.send_message(f"❌ {exc}", ephemeral=True)

        cog: Optional[VCTrackerCog] = self.bot.get_cog("VC Tracker & Challenges")
        if not cog:
            return
        self.parent_view.custom_period = raw
        if self.mode == "leaderboard":
            self.parent_view.timeframe = "custom"
            self.parent_view.page = 0
            embed, total_pages = await cog.build_leaderboard_embed(
                interaction.guild,
                "custom",
                self.parent_view.bucket,
                custom_period=raw,
                page=0,
                per_page=self.parent_view.per_page,
                requester_id=self.parent_view.requester_id or interaction.user.id,
            )
            self.parent_view.total_pages = max(1, total_pages)
            if hasattr(self.parent_view, "_sync_styles"):
                self.parent_view._sync_styles()
        else:
            member = interaction.guild.get_member(self.parent_view.target_id)
            if not member:
                return
            embed = await cog.build_stats_embed(interaction.guild, member, custom_period=raw)
            if hasattr(self.parent_view, "custom_btn"):
                self.parent_view.custom_btn.style = discord.ButtonStyle.success
        await interaction.response.edit_message(embed=embed, view=self.parent_view)


class VCTrackerCog(commands.Cog, name="VC Tracker & Challenges"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.active_sessions: dict[tuple[int, int], dict] = {}
        self.grace_tasks: dict[tuple[int, int], asyncio.Task] = {}

    async def cog_load(self):
        self.flush_vc_sessions.start()

    async def cog_unload(self):
        self.flush_vc_sessions.cancel()
        for t in self.grace_tasks.values():
            if not t.done():
                t.cancel()

    @staticmethod
    def _classify_bucket(voice_state: discord.VoiceState) -> str:
        cam_on = bool(voice_state.self_video)
        ss_on = bool(voice_state.self_stream)
        if cam_on and ss_on:
            return "cam_ss"
        if cam_on:
            return "cam"
        if ss_on:
            return "ss"
        return "plain"

    @staticmethod
    def _is_eligible_for_challenge(voice_state: discord.VoiceState, mode: str) -> bool:
        cam_on = bool(voice_state.self_video)
        ss_on = bool(voice_state.self_stream)
        if mode == "cam":
            return cam_on
        if mode == "ss":
            return ss_on
        if mode == "cam_or_ss":
            return cam_on or ss_on
        if mode == "cam_and_ss":
            return cam_on and ss_on
        return True

    async def _is_channel_tracked(self, guild: discord.Guild, channel: Optional[discord.VoiceChannel]) -> bool:
        if not channel:
            return False
        settings = await db.get_guild_settings(guild.id)
        if settings.get("tempvoice_creator_id") and channel.id == int(settings["tempvoice_creator_id"]):
            return False
        if channel.id in (settings.get("untracked_vcs") or []):
            return False
        tv_room = await db.get_temp_voice_room(channel.id)
        if tv_room and channel.id in (settings.get("untracked_temp_vcs") or []):
            return False
        return True

    async def _start_or_switch_session(self, member: discord.Member, channel: discord.VoiceChannel, bucket: str, now_ts: float):
        key = (member.guild.id, member.id)
        if key in self.active_sessions:
            await self._stop_session(member.guild, member.id, datetime.datetime.fromtimestamp(now_ts, tz=UTC), evaluate=False)
        self.active_sessions[key] = {
            "channel_id": channel.id,
            "bucket": bucket,
            "session_start": now_ts,
            "last_checkpoint": now_ts,
        }
        await db.upsert_checkpoint(member.guild.id, member.id, channel.id, bucket, now_ts, now_ts)

    async def _stop_session(self, guild: discord.Guild, user_id: int, end_dt: datetime.datetime, evaluate: bool = True):
        key = (guild.id, user_id)
        sess = self.active_sessions.pop(key, None)
        await db.delete_checkpoint(guild.id, user_id)
        if not sess:
            return
        last_cp = float(sess.get("last_checkpoint", sess.get("session_start", end_dt.timestamp())))
        end_ts = end_dt.timestamp()
        delta_sec = max(0, int(round(end_ts - last_cp)))
        if delta_sec > 0:
            await db.add_vc_time(
                guild.id,
                user_id,
                delta_sec,
                sess["bucket"],
                channel_id=sess["channel_id"],
                start_utc=datetime.datetime.fromtimestamp(last_cp, tz=UTC),
                end_utc=end_dt,
            )
            await db.reward_study_time(guild.id, user_id, delta_sec, sess["bucket"])
        member = guild.get_member(user_id)
        if evaluate and member and not member.bot:
            st = await db.get_user_vc_stats(guild.id, user_id)
            await evaluate_user_streak(guild, member, int(st["daily_seconds"]))
            await evaluate_member_rank(guild, member, int(st["total_seconds"]))

    def _cancel_grace_task(self, guild_id: int, user_id: int):
        task = self.grace_tasks.pop((guild_id, user_id), None)
        if task and not task.done():
            task.cancel()

    async def _schedule_grace_check(self, member: discord.Member, channel: discord.VoiceChannel, ch_cfg: dict):
        self._cancel_grace_task(member.guild.id, member.id)
        grace_sec = max(5, int(ch_cfg.get("grace_seconds", 30)))
        mode = ch_cfg.get("mode", "cam")

        async def _enforce():
            try:
                await asyncio.sleep(grace_sec)
            except asyncio.CancelledError:
                return
            finally:
                self.grace_tasks.pop((member.guild.id, member.id), None)

            fresh_member = member.guild.get_member(member.id)
            if not fresh_member or not fresh_member.voice or fresh_member.voice.channel != channel:
                return
            if self._is_eligible_for_challenge(fresh_member.voice, mode):
                return

            v_info = await db.record_challenge_violation(member.guild.id, fresh_member.id, channel.id)
            try:
                await fresh_member.move_to(None, reason=f"Challenge VC requirement ({mode}) not met after {grace_sec}s grace")
            except discord.HTTPException:
                pass
            try:
                await fresh_member.send(
                    f"⚠️ You were disconnected from **{channel.name}** in **{member.guild.name}** because you didn't enable "
                    f"**{mode.upper()}** within `{grace_sec}s` (Violation #{v_info['total_violations']} total, #{v_info['daily_violations']} today)."
                )
            except discord.HTTPException:
                pass
            await send_audit_log(
                member.guild,
                "🎥 Challenge VC Disconnect",
                f"{fresh_member.mention} was disconnected from {channel.mention} (`{mode}` grace expired).",
                color=0xE67E22,
                fields=[("Daily Violations", str(v_info["daily_violations"]), True), ("Total Violations", str(v_info["total_violations"]), True)],
            )

        self.grace_tasks[(member.guild.id, member.id)] = asyncio.create_task(_enforce())

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        if member.bot or not member.guild:
            return
        guild = member.guild
        now_dt = datetime.datetime.now(UTC)
        now_ts = now_dt.timestamp()

        before_ch = before.channel if isinstance(before.channel, discord.VoiceChannel) else None
        after_ch = after.channel if isinstance(after.channel, discord.VoiceChannel) else None

        if before_ch != after_ch:
            self._cancel_grace_task(guild.id, member.id)
            if before_ch:
                await self._stop_session(guild, member.id, now_dt, evaluate=True)
            if after_ch and await self._is_channel_tracked(guild, after_ch):
                bucket = self._classify_bucket(after)
                await self._start_or_switch_session(member, after_ch, bucket, now_ts)
                ch_cfg = await db.get_challenge_vc(guild.id, after_ch.id)
                if ch_cfg and not self._is_eligible_for_challenge(after, ch_cfg["mode"]):
                    await self._schedule_grace_check(member, after_ch, ch_cfg)
            return

        if after_ch and await self._is_channel_tracked(guild, after_ch):
            new_bucket = self._classify_bucket(after)
            key = (guild.id, member.id)
            cur_sess = self.active_sessions.get(key)
            if not cur_sess or cur_sess["bucket"] != new_bucket:
                await self._start_or_switch_session(member, after_ch, new_bucket, now_ts)

            ch_cfg = await db.get_challenge_vc(guild.id, after_ch.id)
            if ch_cfg:
                if self._is_eligible_for_challenge(after, ch_cfg["mode"]):
                    self._cancel_grace_task(guild.id, member.id)
                elif (guild.id, member.id) not in self.grace_tasks:
                    await self._schedule_grace_check(member, after_ch, ch_cfg)

    async def recover_and_reconcile_on_startup(self):
        now_dt = datetime.datetime.now(UTC)
        now_ts = now_dt.timestamp()
        checkpoints = await db.get_all_checkpoints()
        cp_map = {(int(c["guild_id"]), int(c["user_id"])): c for c in checkpoints}

        for guild in self.bot.guilds:
            for vc in guild.voice_channels:
                if not await self._is_channel_tracked(guild, vc):
                    continue
                for m in vc.members:
                    if m.bot or not m.voice:
                        continue
                    bucket = self._classify_bucket(m.voice)
                    cp = cp_map.pop((guild.id, m.id), None)
                    if cp:
                        last_cp = float(cp["last_checkpoint"])
                        elapsed = max(0, int(round(now_ts - last_cp)))
                        if elapsed > 0:
                            await db.add_vc_time(
                                guild.id, m.id, elapsed, cp["bucket"],
                                channel_id=vc.id, start_utc=datetime.datetime.fromtimestamp(last_cp, tz=UTC), end_utc=now_dt,
                            )
                            await db.reward_study_time(guild.id, m.id, elapsed, cp["bucket"])
                        start_ts = float(cp["session_start"])
                    else:
                        start_ts = now_ts
                    self.active_sessions[(guild.id, m.id)] = {
                        "channel_id": vc.id,
                        "bucket": bucket,
                        "session_start": start_ts,
                        "last_checkpoint": now_ts,
                    }
                    await db.upsert_checkpoint(guild.id, m.id, vc.id, bucket, start_ts, now_ts)

                    ch_cfg = await db.get_challenge_vc(guild.id, vc.id)
                    if ch_cfg and not self._is_eligible_for_challenge(m.voice, ch_cfg["mode"]):
                        await self._schedule_grace_check(m, vc, ch_cfg)

            for (gid, uid), cp in list(cp_map.items()):
                if gid == guild.id:
                    last_cp = float(cp["last_checkpoint"])
                    elapsed = max(0, int(round(now_ts - last_cp)))
                    if elapsed > 0:
                        await db.add_vc_time(
                            gid, uid, elapsed, cp["bucket"],
                            channel_id=int(cp["channel_id"]),
                            start_utc=datetime.datetime.fromtimestamp(last_cp, tz=UTC),
                            end_utc=now_dt,
                        )
                    await db.delete_checkpoint(gid, uid)

    @tasks.loop(minutes=5)
    async def flush_vc_sessions(self):
        if not self.active_sessions:
            return
        now_dt = datetime.datetime.now(UTC)
        now_ts = now_dt.timestamp()
        for (gid, uid), sess in list(self.active_sessions.items()):
            guild = self.bot.get_guild(gid)
            if not guild:
                continue
            member = guild.get_member(uid)
            if not member or not member.voice or member.voice.channel is None:
                await self._stop_session(guild, uid, now_dt, evaluate=True)
                continue
            last_cp = float(sess.get("last_checkpoint", now_ts))
            delta = max(0, int(round(now_ts - last_cp)))
            if delta > 0:
                await db.add_vc_time(
                    gid, uid, delta, sess["bucket"],
                    channel_id=sess["channel_id"],
                    start_utc=datetime.datetime.fromtimestamp(last_cp, tz=UTC),
                    end_utc=now_dt,
                )
                await db.reward_study_time(gid, uid, delta, sess["bucket"])
                sess["last_checkpoint"] = now_ts
                await db.upsert_checkpoint(gid, uid, sess["channel_id"], sess["bucket"], sess["session_start"], now_ts)
                st = await db.get_user_vc_stats(gid, uid)
                await evaluate_user_streak(guild, member, int(st["daily_seconds"]))
                await evaluate_member_rank(guild, member, int(st["total_seconds"]))

    @flush_vc_sessions.before_loop
    async def before_flush(self):
        await self.bot.wait_until_ready()

    async def _compute_live_pending_by_timeframe(self, guild_id: int, now_utc: datetime.datetime) -> dict[int, dict[str, int]]:
        today_p = resolve_custom_ist_period("today")
        week_p = resolve_custom_ist_period("this week")
        month_p = resolve_custom_ist_period("this month")
        out: dict[int, dict[str, int]] = {}
        now_ts = now_utc.timestamp()

        for (gid, uid), sess in list(self.active_sessions.items()):
            if gid != guild_id:
                continue
            cp_ts = float(sess.get("last_checkpoint", now_ts))
            if now_ts <= cp_ts:
                continue
            bkt = sess["bucket"] if sess["bucket"] in {"plain", "cam", "ss", "cam_ss"} else "plain"

            def _ov(p: dict) -> int:
                s = max(cp_ts, p["start_utc"].timestamp())
                e = min(now_ts, p["end_utc"].timestamp())
                return max(0, int(round(e - s)))

            d = out.setdefault(uid, {"total": 0, "today": 0, "weekly": 0, "monthly": 0, "plain": 0, "cam": 0, "ss": 0, "cam_ss": 0})
            tot = int(round(now_ts - cp_ts))
            d["total"] += tot
            d["today"] += _ov(today_p)
            d["weekly"] += _ov(week_p)
            d["monthly"] += _ov(month_p)
            d[bkt] += tot
        return out

    def _compute_live_overlap_for_window(
        self, guild_id: int, start_utc: datetime.datetime, end_utc: datetime.datetime, now_utc: datetime.datetime
    ) -> dict[int, dict[str, int]]:
        s_ts = start_utc.timestamp()
        e_ts = end_utc.timestamp()
        now_ts = now_utc.timestamp()
        out: dict[int, dict[str, int]] = {}
        for (gid, uid), sess in list(self.active_sessions.items()):
            if gid != guild_id:
                continue
            cp_ts = float(sess.get("last_checkpoint", now_ts))
            ov_s = max(cp_ts, s_ts)
            ov_e = min(now_ts, e_ts)
            if ov_e <= ov_s:
                continue
            dur = int(round(ov_e - ov_s))
            bkt = sess["bucket"]
            d = out.setdefault(uid, {"total": 0, "plain": 0, "cam": 0, "ss": 0, "cam_ss": 0})
            d["total"] += dur
            d[bkt if bkt in d else "plain"] += dur
        return out

    async def build_stats_embed(self, guild: discord.Guild, member: discord.Member, custom_period: Optional[str] = None) -> discord.Embed:
        now_utc = datetime.datetime.now(UTC)
        stats = await db.get_user_vc_stats(guild.id, member.id)
        live_map = await self._compute_live_pending_by_timeframe(guild.id, now_utc)
        live = live_map.get(member.id, {})
        tiers = await db.get_voice_ranks(guild.id)

        if custom_period:
            period = resolve_custom_ist_period(custom_period)
            logged = await db.get_vc_interval_totals(guild.id, period["start_utc"], period["end_utc"], user_id=member.id)
            live_w = self._compute_live_overlap_for_window(guild.id, period["start_utc"], period["end_utc"], now_utc).get(member.id, {})
            u_log = logged.get(member.id, {})
            p_sec = u_log.get("total", 0) + live_w.get("total", 0)
            p_plain = u_log.get("plain", 0) + live_w.get("plain", 0)
            p_cam = u_log.get("cam", 0) + live_w.get("cam", 0)
            p_ss = u_log.get("ss", 0) + live_w.get("ss", 0)
            p_cam_ss = u_log.get("cam_ss", 0) + live_w.get("cam_ss", 0)

            embed = discord.Embed(
                title=f"📊 Custom Period Stats — {member.display_name}",
                description=f"**Window:** `{period['label']}`",
                color=0x5865F2,
            )
            embed.set_thumbnail(url=member.display_avatar.url)
            embed.add_field(name="⏱️ Period Total", value=f"**{format_seconds(p_sec)}** ({format_hours_decimal(p_sec)})", inline=False)
            embed.add_field(
                name="🎥 Mode Breakdown (Period)",
                value=(
                    f"• 🎧 Plain VC: `{format_seconds(p_plain)}`\n"
                    f"• 📹 Cam Only: `{format_seconds(p_cam)}`\n"
                    f"• 🖥️ SS Only: `{format_seconds(p_ss)}`\n"
                    f"• 🎥 Cam + SS: `{format_seconds(p_cam_ss)}`"
                ),
                inline=False,
            )
            return embed

        today_sec = int(stats["daily_seconds"]) + live.get("today", 0)
        week_sec = int(stats["weekly_seconds"]) + live.get("weekly", 0)
        month_sec = int(stats["monthly_seconds"]) + live.get("monthly", 0)
        all_sec = int(stats["total_seconds"]) + live.get("total", 0)

        plain_sec = int(stats["plain_seconds"]) + live.get("plain", 0)
        cam_sec = int(stats["cam_seconds"]) + live.get("cam", 0)
        ss_sec = int(stats["ss_seconds"]) + live.get("ss", 0)
        cam_ss_sec = int(stats["cam_ss_seconds"]) + live.get("cam_ss", 0)

        cur_tier, next_tier, cur_h = compute_rank_standing(all_sec, tiers)
        rank_line = f"{cur_tier.get('badge', '🏅')} <@&{cur_tier['role_id']}>" if cur_tier else "Unranked"
        if next_tier:
            req_h = float(next_tier["required_hours"])
            rank_line += f"\n`{build_progress_bar(cur_h, req_h, 12)}` (`{cur_h:.2f}h / {req_h:g}h` → <@&{next_tier['role_id']}>)"

        embed = discord.Embed(title=f"📈 Study Stats — {member.display_name}", color=0x5865F2)
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="☀️ Today (IST)", value=f"**{format_seconds(today_sec)}** ({format_hours_decimal(today_sec)})", inline=True)
        embed.add_field(name="📅 This Week", value=f"**{format_seconds(week_sec)}** ({format_hours_decimal(week_sec)})", inline=True)
        embed.add_field(name="🗓️ This Month", value=f"**{format_seconds(month_sec)}** ({format_hours_decimal(month_sec)})", inline=True)
        embed.add_field(name="🏆 All-Time", value=f"**{format_seconds(all_sec)}** ({format_hours_decimal(all_sec)})", inline=False)
        embed.add_field(
            name="🎥 Exclusive Mode Breakdown",
            value=(
                f"• 🎧 Plain VC: `{format_seconds(plain_sec)}`\n"
                f"• 📹 Cam Only: `{format_seconds(cam_sec)}`\n"
                f"• 🖥️ SS Only: `{format_seconds(ss_sec)}`\n"
                f"• 🎥 Cam + SS: `{format_seconds(cam_ss_sec)}`"
            ),
            inline=False,
        )
        embed.add_field(name="🎖️ Voice Rank Progress", value=rank_line, inline=False)
        return embed

    async def build_leaderboard_embed(
        self,
        guild: discord.Guild,
        timeframe: str,
        bucket: str,
        custom_period: Optional[str] = None,
        page: int = 0,
        per_page: int = 10,
        requester_id: Optional[int] = None,
    ) -> tuple[discord.Embed, int]:
        now_utc = datetime.datetime.now(UTC)

        if timeframe == "custom" or custom_period:
            period = resolve_custom_ist_period(custom_period or "today")
            logged = await db.get_vc_interval_totals(guild.id, period["start_utc"], period["end_utc"])
            live_ov = self._compute_live_overlap_for_window(guild.id, period["start_utc"], period["end_utc"], now_utc)
            combined: dict[int, int] = {}
            for uid in set(logged.keys()) | set(live_ov.keys()):
                a = logged.get(uid, {})
                b = live_ov.get(uid, {})
                val = a.get(bucket, 0) + b.get(bucket, 0) if bucket != "all" else a.get("total", 0) + b.get("total", 0)
                if val > 0:
                    combined[uid] = val
            ranked = sorted(combined.items(), key=lambda x: x[1], reverse=True)
            tf_label = period["label"]
        else:
            tf_bounds_map = {
                "daily": ("today", "Daily (Today IST)"),
                "weekly": ("this week", "Weekly (IST)"),
                "monthly": ("this month", f"Monthly ({get_ist_now().strftime('%B')})"),
            }
            if timeframe in tf_bounds_map:
                p_key, tf_label = tf_bounds_map[timeframe]
                period = resolve_custom_ist_period(p_key)
                logged = await db.get_vc_interval_totals(guild.id, period["start_utc"], period["end_utc"])
                live_ov = self._compute_live_overlap_for_window(guild.id, period["start_utc"], period["end_utc"], now_utc)

                legacy_col = {"daily": "daily_seconds", "weekly": "weekly_seconds", "monthly": "monthly_seconds"}[timeframe]
                legacy_rows = await db.get_leaderboard_rows(guild.id, field=legacy_col, limit=2000)
                legacy_map = {int(r["user_id"]): int(r.get(legacy_col, 0)) for r in legacy_rows if int(r.get(legacy_col, 0)) > 0}

                totals: dict[int, int] = {}
                all_uids = set(logged.keys()) | set(live_ov.keys()) | (set(legacy_map.keys()) if bucket == "all" and not logged else set())
                for uid in all_uids:
                    a = logged.get(uid, {})
                    b = live_ov.get(uid, {})
                    if bucket != "all":
                        val = a.get(bucket, 0) + b.get(bucket, 0)
                    else:
                        logged_plus_live = a.get("total", 0) + b.get("total", 0)
                        leg = legacy_map.get(uid, 0)
                        val = max(logged_plus_live, leg)
                    if val > 0:
                        totals[uid] = val
                ranked = sorted(totals.items(), key=lambda x: x[1], reverse=True)
            else:
                tf_label = "All-Time"
                col = f"{bucket}_seconds" if bucket in {"plain", "cam", "ss", "cam_ss"} else "total_seconds"
                base_rows = await db.get_leaderboard_rows(guild.id, field=col, limit=2000)
                live_map = await self._compute_live_pending_by_timeframe(guild.id, now_utc)
                lv_key = bucket if bucket in {"plain", "cam", "ss", "cam_ss"} else "total"

                totals = {}
                for r in base_rows:
                    uid = int(r["user_id"])
                    val = int(r.get(col, 0)) + live_map.get(uid, {}).get(lv_key, 0)
                    if val > 0:
                        totals[uid] = val

                for uid, lv in live_map.items():
                    if lv.get(lv_key, 0) > 0 and uid not in totals:
                        totals[uid] = lv[lv_key]

                ranked = sorted(totals.items(), key=lambda x: x[1], reverse=True)

        total_entries = len(ranked)
        total_pages = max(1, math.ceil(total_entries / max(1, per_page)))
        safe_page = max(0, min(page, total_pages - 1))
        start_idx = safe_page * per_page
        end_idx = start_idx + per_page
        page_slice = ranked[start_idx:end_idx]

        mode_suffix = f" • {bucket.upper()}" if bucket != "all" else ""
        title = f"🏆 Study Leaderboard ({tf_label}){mode_suffix}"

        medals = ["🥇", "🥈", "🥉"]
        lines = []
        for offset, (uid, sec) in enumerate(page_slice):
            rank_num = start_idx + offset + 1
            prefix = medals[rank_num - 1] if rank_num <= 3 else f"`#{rank_num}`"
            m = guild.get_member(uid)
            nm = discord.utils.escape_markdown(m.display_name) if m else f"<@{uid}>"
            lines.append(f"{prefix} **{nm}** — `{format_seconds(sec)}` ({format_hours_decimal(sec)})")

        req_member = guild.get_member(requester_id) if requester_id else None
        req_name = req_member.display_name if req_member else (f"<@{requester_id}>" if requester_id else "Member")

        storage_note = ""
        if not db.use_postgres:
            storage_note = (
                "⚠️ *Running on local SQLite fallback (not connected to PostgreSQL cloud yet). "
                "Check `DATABASE_URL` in Render Environment variables so past cloud data persists across redeploys.*\n\n"
            )

        embed = discord.Embed(
            title=title,
            description=(storage_note + "\n".join(lines)) if lines else (storage_note + "*No study time recorded yet.*"),
            color=0xF1C40F,
        )
        embed.set_footer(
            text=f"Page {safe_page + 1}/{total_pages} • {total_entries} studier(s) • Requested by {req_name} • Resets 00:00 IST"
        )
        return embed, total_pages

    @app_commands.command(name="stats", description="View your or another member's VC study stats, rank progress, or custom IST period")
    @app_commands.guild_only()
    async def stats_cmd(
        self,
        interaction: discord.Interaction,
        member: Optional[discord.Member] = None,
        period: Optional[str] = None,
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        target = member or interaction.user
        if not isinstance(target, discord.Member):
            target = interaction.guild.get_member(target.id)
        if not target:
            return await interaction.response.send_message("❌ Could not resolve server member.", ephemeral=True)
        try:
            embed = await self.build_stats_embed(interaction.guild, target, custom_period=period)
        except ValueError as exc:
            return await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
        view = StatsExplorerView(self.bot, interaction.guild.id, target.id, period)
        await interaction.response.send_message(embed=embed, view=view)

    @app_commands.command(name="leaderboard", description="View VC study leaderboards across Today, Week, Month, All-Time, or Custom IST periods")
    @app_commands.guild_only()
    @app_commands.choices(
        timeframe=[
            app_commands.Choice(name="Daily (Today IST)", value="daily"),
            app_commands.Choice(name="Weekly (IST)", value="weekly"),
            app_commands.Choice(name="Monthly (IST)", value="monthly"),
            app_commands.Choice(name="All-Time", value="all_time"),
        ],
        mode=[
            app_commands.Choice(name="All Modes Combined", value="all"),
            app_commands.Choice(name="Plain VC", value="plain"),
            app_commands.Choice(name="Cam Only", value="cam"),
            app_commands.Choice(name="Screen Share Only", value="ss"),
            app_commands.Choice(name="Cam + Screen Share", value="cam_ss"),
        ],
    )
    async def leaderboard_cmd(
        self,
        interaction: discord.Interaction,
        timeframe: str = "weekly",
        mode: str = "all",
        period: Optional[str] = None,
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        tf = "custom" if period else timeframe
        per_page = 10
        try:
            embed, total_pages = await self.build_leaderboard_embed(
                interaction.guild, tf, mode, custom_period=period, page=0, per_page=per_page, requester_id=interaction.user.id
            )
        except ValueError as exc:
            return await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
        view = LeaderboardExplorerView(
            self.bot,
            interaction.guild.id,
            tf,
            mode,
            custom_period=period,
            page=0,
            per_page=per_page,
            total_pages=total_pages,
            requester_id=interaction.user.id,
        )
        await interaction.response.send_message(embed=embed, view=view)

    @app_commands.command(name="challenge-vc-setup", description="Admin: Configure Cam/Screen-Share accountability VCs with grace period")
    @app_commands.guild_only()
    @app_commands.choices(
        mode=[
            app_commands.Choice(name="Cam Required", value="cam"),
            app_commands.Choice(name="Screen Share Required", value="ss"),
            app_commands.Choice(name="Cam OR Screen Share Required", value="cam_or_ss"),
            app_commands.Choice(name="Cam AND Screen Share Required", value="cam_and_ss"),
        ]
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def challenge_vc_setup_cmd(
        self,
        interaction: discord.Interaction,
        channel: discord.VoiceChannel,
        enabled: bool = True,
        mode: str = "cam",
        grace_seconds: app_commands.Range[int, 10, 300] = 30,
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        if not enabled:
            await db.remove_challenge_vc(interaction.guild.id, channel.id)
            return await interaction.response.send_message(f"✅ Disabled challenge enforcement on {channel.mention}.", ephemeral=True)
        await db.set_challenge_vc(interaction.guild.id, channel.id, mode, grace_seconds)
        await interaction.response.send_message(
            f"✅ Configured {channel.mention} as a **`{mode}`** challenge VC (`{grace_seconds}s` grace period).",
            ephemeral=True,
        )

    @app_commands.command(name="challenge-stats", description="View your or another member's Challenge VC violation history")
    @app_commands.guild_only()
    async def challenge_stats_cmd(self, interaction: discord.Interaction, member: Optional[discord.Member] = None):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        target = member or interaction.user
        rows = await db.get_user_challenge_violations(interaction.guild.id, target.id)
        if not rows:
            return await interaction.response.send_message(
                f"✅ **{target.display_name}** has **0** Challenge VC violations!", ephemeral=True
            )
        lines = []
        tot_all = 0
        tot_day = 0
        for r in rows:
            tot_all += int(r["total_violations"])
            tot_day += int(r["daily_violations"])
            lines.append(
                f"• <#{r['channel_id']}> — **{r['daily_violations']}** today • **{r['total_violations']}** total"
            )
        embed = discord.Embed(
            title=f"🎥 Challenge VC Violations — {target.display_name}",
            description="\n".join(lines),
            color=0xE67E22,
        )
        embed.set_footer(text=f"Today: {tot_day} • All-Time: {tot_all}")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="tracker-adjust", description="Admin: Add or subtract study seconds for a member and log to Audit Channel")
    @app_commands.guild_only()
    @app_commands.choices(
        bucket=[
            app_commands.Choice(name="Plain VC", value="plain"),
            app_commands.Choice(name="Cam Only", value="cam"),
            app_commands.Choice(name="Screen Share Only", value="ss"),
            app_commands.Choice(name="Cam + Screen Share", value="cam_ss"),
        ]
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def tracker_adjust_cmd(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        delta_seconds: app_commands.Range[int, -86400, 86400],
        bucket: str = "plain",
        reason: str = "Manual admin tracker adjustment",
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        now_dt = datetime.datetime.now(UTC)
        await db.add_vc_time(
            interaction.guild.id,
            member.id,
            int(delta_seconds),
            bucket,
            channel_id=0,
            start_utc=now_dt,
            end_utc=now_dt,
        )
        st = await db.get_user_vc_stats(interaction.guild.id, member.id)
        if not member.bot:
            await evaluate_user_streak(interaction.guild, member, int(st["daily_seconds"]))
            await evaluate_member_rank(interaction.guild, member, int(st["total_seconds"]))

        sign_txt = f"+{int(delta_seconds)}s" if int(delta_seconds) > 0 else f"{int(delta_seconds)}s"
        await send_audit_log(
            interaction.guild,
            "🛠️ Manual Tracker Adjustment",
            f"**Admin:** {interaction.user.mention}\n**Member:** {member.mention}\n**Adjustment:** `{sign_txt}` (`{bucket}`)\n**Reason:** {reason}",
            color=0x3498DB,
        )
        await interaction.response.send_message(
            f"✅ Adjusted {member.mention}'s study time by **`{sign_txt}`** (`{bucket}`). New All-Time: **`{format_seconds(int(st['total_seconds']))}`**.",
            ephemeral=True,
        )

    @app_commands.command(name="auditlog-setup", description="Admin: Set or disable the server Audit Log channel")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_guild=True)
    async def auditlog_setup_cmd(
        self,
        interaction: discord.Interaction,
        channel: Optional[discord.TextChannel] = None,
        disable: bool = False,
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        if disable or channel is None:
            await db.update_guild_setting(interaction.guild.id, "audit_channel_id", None)
            return await interaction.response.send_message("✅ Disabled the server Audit Log channel.", ephemeral=True)
        await db.update_guild_setting(interaction.guild.id, "audit_channel_id", channel.id)
        await interaction.response.send_message(f"✅ Audit Log channel set to {channel.mention}.", ephemeral=True)

    @app_commands.command(name="untracked", description="Admin: Exclude or re-include voice channels (or TempVoice rooms) from study tracking")
    @app_commands.guild_only()
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Add Untracked VC", value="add"),
            app_commands.Choice(name="Remove Untracked VC (Re-enable Tracking)", value="remove"),
            app_commands.Choice(name="List Untracked VCs", value="list"),
            app_commands.Choice(name="Clear All Untracked VCs", value="clear"),
        ]
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def untracked_cmd(
        self,
        interaction: discord.Interaction,
        action: str = "list",
        channel: Optional[discord.VoiceChannel] = None,
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        guild = interaction.guild
        gid = guild.id
        settings = await db.get_guild_settings(gid)
        untracked_vcs = [int(cid) for cid in (settings.get("untracked_vcs") or [])]
        untracked_temp_vcs = [int(cid) for cid in (settings.get("untracked_temp_vcs") or [])]

        if action == "list":
            hub_id = settings.get("tempvoice_creator_id")
            lines = []
            if hub_id:
                lines.append(f"• <#{hub_id}> *(TempVoice Hub — automatically untracked)*")
            for cid in untracked_vcs:
                lines.append(f"• <#{cid}> (`ID: {cid}`)")
            for cid in untracked_temp_vcs:
                if cid not in untracked_vcs:
                    lines.append(f"• <#{cid}> *(TempVoice Room • `ID: {cid}`)*")
            embed = discord.Embed(
                title="🚫 Untracked Voice Channels",
                description="\n".join(lines) if lines else "*All voice channels (except the TempVoice Hub) are currently tracked!*",
                color=0x95A5A6,
            )
            return await interaction.response.send_message(embed=embed, ephemeral=True)

        if action == "clear":
            await db.update_guild_setting(gid, "untracked_vcs", [])
            await db.update_guild_setting(gid, "untracked_temp_vcs", [])
            now_dt = datetime.datetime.now(UTC)
            now_ts = now_dt.timestamp()
            for vc in guild.voice_channels:
                if await self._is_channel_tracked(guild, vc):
                    for m in vc.members:
                        if not m.bot and m.voice and (gid, m.id) not in self.active_sessions:
                            await self._start_or_switch_session(m, vc, self._classify_bucket(m.voice), now_ts)
            return await interaction.response.send_message(
                "✅ Cleared all untracked voice channels and resumed tracking for active members.",
                ephemeral=True,
            )

        if not channel:
            return await interaction.response.send_message("❌ Please select a `channel` (Voice Channel).", ephemeral=True)

        is_temp_room = (await db.get_temp_voice_room(channel.id)) is not None
        now_dt = datetime.datetime.now(UTC)
        now_ts = now_dt.timestamp()

        if action == "add":
            if is_temp_room:
                if channel.id not in untracked_temp_vcs:
                    untracked_temp_vcs.append(channel.id)
                    await db.update_guild_setting(gid, "untracked_temp_vcs", untracked_temp_vcs)
            else:
                if channel.id not in untracked_vcs:
                    untracked_vcs.append(channel.id)
                    await db.update_guild_setting(gid, "untracked_vcs", untracked_vcs)

            for m in channel.members:
                if not m.bot and (gid, m.id) in self.active_sessions:
                    await self._stop_session(guild, m.id, now_dt, evaluate=True)

            return await interaction.response.send_message(
                f"🚫 {channel.mention} is now **untracked** — time spent here will not count toward stats, streaks, ranks, or coins.",
                ephemeral=True,
            )

        if action == "remove":
            if channel.id in untracked_vcs:
                untracked_vcs = [cid for cid in untracked_vcs if cid != channel.id]
                await db.update_guild_setting(gid, "untracked_vcs", untracked_vcs)
            if channel.id in untracked_temp_vcs:
                untracked_temp_vcs = [cid for cid in untracked_temp_vcs if cid != channel.id]
                await db.update_guild_setting(gid, "untracked_temp_vcs", untracked_temp_vcs)

            if await self._is_channel_tracked(guild, channel):
                for m in channel.members:
                    if not m.bot and m.voice and (gid, m.id) not in self.active_sessions:
                        await self._start_or_switch_session(m, channel, self._classify_bucket(m.voice), now_ts)

            return await interaction.response.send_message(
                f"✅ {channel.mention} is now **tracked** again!",
                ephemeral=True,
            )


# ==============================================================================
# SECTION 6: VOICE RANKS COG
# ==============================================================================

class VoiceRanksCog(commands.Cog, name="Voice Ranks"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="ranks", description="View the Voice Ranks ladder, your progress, or manage rank tiers (Admin)")
    @app_commands.guild_only()
    @app_commands.choices(
        action=[
            app_commands.Choice(name="View Ranks Ladder", value="view"),
            app_commands.Choice(name="Add / Update Rank Tier (Admin)", value="add"),
            app_commands.Choice(name="Remove Rank Tier (Admin)", value="remove"),
            app_commands.Choice(name="Sync Member Rank Roles (Admin)", value="sync"),
        ]
    )
    async def ranks_cmd(
        self,
        interaction: discord.Interaction,
        action: str = "view",
        role: Optional[discord.Role] = None,
        required_hours: Optional[app_commands.Range[float, 0.1, 100000.0]] = None,
        badge: str = "🏅",
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        guild = interaction.guild
        gid = guild.id

        if action in {"add", "remove", "sync"} and not interaction.user.guild_permissions.manage_guild:
            return await interaction.response.send_message("❌ Manage Server permission is required for rank management.", ephemeral=True)

        if action == "add":
            if not role or required_hours is None:
                return await interaction.response.send_message("❌ Specify both `role` and `required_hours`.", ephemeral=True)
            await db.upsert_voice_rank(gid, role.id, float(required_hours), (badge or "🏅").strip()[:10])
            return await interaction.response.send_message(
                f"✅ Saved rank tier {role.mention} at **{float(required_hours):g}h** ({badge}).",
                ephemeral=True,
            )

        if action == "remove":
            if not role:
                return await interaction.response.send_message("❌ Specify a `role` to remove.", ephemeral=True)
            await db.remove_voice_rank(gid, role.id)
            return await interaction.response.send_message(f"🗑️ Removed {role.mention} from Voice Ranks.", ephemeral=True)

        if action == "sync":
            await interaction.response.defer(ephemeral=True)
            rows = await db.get_leaderboard_rows(gid, field="total_seconds", limit=2000)
            updated = 0
            for r in rows:
                m = guild.get_member(int(r["user_id"]))
                if m and not m.bot:
                    await evaluate_member_rank(guild, m, int(r.get("total_seconds", 0)))
                    updated += 1
            return await interaction.followup.send(f"🔄 Evaluated rank roles for **{updated}** cached member(s).", ephemeral=True)

        tiers = await db.get_voice_ranks(gid)
        if not tiers:
            return await interaction.response.send_message("ℹ️ No Voice Ranks configured yet.", ephemeral=True)

        stats = await db.get_user_vc_stats(gid, interaction.user.id)
        tracker_cog: Optional[VCTrackerCog] = self.bot.get_cog("VC Tracker & Challenges")
        live_total = 0
        if tracker_cog:
            live_map = await tracker_cog._compute_live_pending_by_timeframe(gid, datetime.datetime.now(UTC))
            live_total = live_map.get(interaction.user.id, {}).get("total", 0)
        total_sec = int(stats["total_seconds"]) + live_total
        cur_tier, next_tier, cur_h = compute_rank_standing(total_sec, tiers)

        lines = []
        for idx, t in enumerate(tiers, start=1):
            req_h = float(t["required_hours"])
            unlocked = cur_h >= req_h
            mark = "✅" if unlocked else "🔒"
            lines.append(f"{mark} `#{idx}` {t.get('badge', '🏅')} <@&{t['role_id']}> — **{req_h:g}h**")

        footer_txt = f"Your Study Time: {cur_h:.2f}h"
        if next_tier:
            footer_txt += f" • Next: {float(next_tier['required_hours']):g}h"

        embed = discord.Embed(
            title=f"🎖️ Voice Ranks Ladder — {guild.name}",
            description="\n".join(lines),
            color=0x9B59B6,
        )
        embed.set_footer(text=footer_txt)
        await interaction.response.send_message(embed=embed)


# ==============================================================================
# SECTION 7: ECONOMY & ROLE SHOP COG
# ==============================================================================

class ShopBrowseView(discord.ui.View):
    def __init__(self, bot: commands.Bot, guild_id: int, items: list[dict]):
        super().__init__(timeout=180)
        self.bot = bot
        self.guild_id = guild_id
        self.items = items

    @discord.ui.select(
        placeholder="Select a shop role to buy...",
        min_values=1,
        max_values=1,
    )
    async def select_role(self, interaction: discord.Interaction, select: discord.ui.Select):
        if not interaction.guild:
            return
        role_id = int(select.values[0])
        cog: Optional[EconomyShopCog] = self.bot.get_cog("Economy & Role Shop")
        if not cog:
            return
        await cog.process_role_purchase(interaction, role_id)


class EconomyShopCog(commands.Cog, name="Economy & Role Shop"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        self.rental_sweep_loop.start()

    async def cog_unload(self):
        self.rental_sweep_loop.cancel()

    @tasks.loop(minutes=15)
    async def rental_sweep_loop(self):
        await self.sweep_expired_rentals()

    @rental_sweep_loop.before_loop
    async def before_rental_sweep(self):
        await self.bot.wait_until_ready()

    async def sweep_expired_rentals(self):
        now_ts = datetime.datetime.now(UTC).timestamp()
        expired = await db.get_expired_rentals(now_ts)
        for r in expired:
            gid = int(r["guild_id"])
            uid = int(r["user_id"])
            rid = int(r["role_id"])
            await db.delete_rental(gid, uid, rid)
            guild = self.bot.get_guild(gid)
            if not guild:
                continue
            member = guild.get_member(uid)
            role = guild.get_role(rid)
            if member and role and role in member.roles:
                try:
                    await member.remove_roles(role, reason="Shop role rental expired")
                except discord.HTTPException:
                    pass

    async def process_role_purchase(self, interaction: discord.Interaction, role_id: int):
        if not interaction.guild:
            return
        guild = interaction.guild
        member = interaction.user if isinstance(interaction.user, discord.Member) else guild.get_member(interaction.user.id)
        role = guild.get_role(role_id)
        if not member or not role:
            return await interaction.response.send_message("❌ Role or member not found.", ephemeral=True)

        me = guild.me
        if not me or not me.guild_permissions.manage_roles or role.managed or me.top_role <= role:
            return await interaction.response.send_message(
                f"❌ I cannot assign {role.mention} due to role hierarchy or missing `Manage Roles` permission.",
                ephemeral=True,
            )

        shop_item = await db.get_shop_role(guild.id, role_id)
        if not shop_item:
            return await interaction.response.send_message("❌ That role is no longer in the shop.", ephemeral=True)

        duration_days = shop_item.get("duration_days")
        if not duration_days and role in member.roles:
            return await interaction.response.send_message(f"ℹ️ You already own the permanent role {role.mention}!", ephemeral=True)

        ok, msg, item, new_bal = await db.purchase_shop_role_atomic(guild.id, member.id, role_id)
        if not ok:
            return await interaction.response.send_message(f"❌ {msg}", ephemeral=True)

        try:
            await member.add_roles(role, reason="Purchased role from study coin shop")
        except discord.HTTPException as exc:
            await db.add_coins(guild.id, member.id, int(item["price"]))
            return await interaction.response.send_message(
                f"❌ Failed to assign {role.mention} (`{exc}`). Your coins have been refunded.",
                ephemeral=True,
            )

        dur_txt = f" for **{int(duration_days)} day(s)**" if duration_days else " (**Permanent**)"
        await interaction.response.send_message(
            f"🎉 Purchased {role.mention}{dur_txt} for **{int(item['price']):,}** coins! Remaining balance: **{new_bal:,}** coins.",
            ephemeral=True,
        )

    @app_commands.command(name="balance", description="Check your or another member's coin wallet and daily study goal status")
    @app_commands.guild_only()
    async def balance_cmd(self, interaction: discord.Interaction, member: Optional[discord.Member] = None):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        target = member or interaction.user
        gid = interaction.guild.id
        wallet = await db.get_wallet(gid, target.id)
        settings = await db.get_guild_settings(gid)
        stats = await db.get_user_vc_stats(gid, target.id)

        goal_h = float(settings.get("daily_goal_hours", 2.0))
        today_h = int(stats.get("daily_seconds", 0)) / 3600.0
        goal_done = today_h >= goal_h

        embed = discord.Embed(title=f"🪙 Coin Wallet — {target.display_name}", color=0xF1C40F)
        embed.set_thumbnail(url=target.display_avatar.url)
        embed.add_field(name="Balance", value=f"**{int(wallet['balance']):,}** coins", inline=True)
        embed.add_field(
            name="Daily Goal Bonus",
            value=f"{'✅ Unlocked Today' if goal_done else f'{today_h:.2f}h / {goal_h:g}h'} (+{int(settings.get('daily_goal_bonus_coins', 150))} coins)",
            inline=True,
        )
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="daily", description="Claim your daily coin reward (resets at 00:00 IST)")
    @app_commands.guild_only()
    async def daily_cmd(self, interaction: discord.Interaction):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        today_ist = get_ist_date_str()
        claimed, new_bal, reward = await db.claim_daily_coins_atomic(interaction.guild.id, interaction.user.id, today_ist, reward_amount=100)
        if not claimed:
            return await interaction.response.send_message(
                f"⏳ You already claimed today's daily reward! Next reset is at **00:00 IST**. Balance: **{new_bal:,}** coins.",
                ephemeral=True,
            )
        await interaction.response.send_message(
            f"🎁 Claimed **+{reward:,}** daily coins! New balance: **{new_bal:,}** coins.",
            ephemeral=True,
        )

    @app_commands.command(name="pay", description="Transfer coins from your balance to another member")
    @app_commands.guild_only()
    async def pay_cmd(
        self,
        interaction: discord.Interaction,
        recipient: discord.Member,
        amount: app_commands.Range[int, 1, 10000000],
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        if recipient.bot:
            return await interaction.response.send_message("❌ You cannot send coins to a bot.", ephemeral=True)
        ok, msg, sender_bal, _ = await db.transfer_coins_atomic(interaction.guild.id, interaction.user.id, recipient.id, int(amount))
        if not ok:
            return await interaction.response.send_message(f"❌ {msg}", ephemeral=True)
        await interaction.response.send_message(
            f"💸 Sent **{int(amount):,}** coins to {recipient.mention}! Your new balance: **{sender_bal:,}** coins."
        )

    @app_commands.command(name="shop", description="Browse the server Role Shop or add/remove shop roles (Admin)")
    @app_commands.guild_only()
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Browse Role Shop", value="browse"),
            app_commands.Choice(name="Add / Update Shop Role (Admin)", value="add"),
            app_commands.Choice(name="Remove Shop Role (Admin)", value="remove"),
        ]
    )
    async def shop_cmd(
        self,
        interaction: discord.Interaction,
        action: str = "browse",
        role: Optional[discord.Role] = None,
        price: Optional[app_commands.Range[int, 1, 10000000]] = None,
        duration_days: Optional[app_commands.Range[int, 1, 365]] = None,
        description: str = "",
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        gid = interaction.guild.id

        if action in {"add", "remove"} and not interaction.user.guild_permissions.manage_guild:
            return await interaction.response.send_message("❌ Manage Server permission is required to edit the shop.", ephemeral=True)

        if action == "add":
            if not role or price is None:
                return await interaction.response.send_message("❌ Specify both `role` and `price`.", ephemeral=True)
            await db.upsert_shop_role(gid, role.id, int(price), int(duration_days) if duration_days else None, description[:200])
            dur_txt = f" ({int(duration_days)}d rental)" if duration_days else " (Permanent)"
            return await interaction.response.send_message(
                f"✅ Added {role.mention} to the shop for **{int(price):,}** coins{dur_txt}.",
                ephemeral=True,
            )

        if action == "remove":
            if not role:
                return await interaction.response.send_message("❌ Specify a `role` to remove.", ephemeral=True)
            await db.remove_shop_role(gid, role.id)
            return await interaction.response.send_message(f"🗑️ Removed {role.mention} from the shop.", ephemeral=True)

        items = await db.get_shop_roles(gid)
        if not items:
            return await interaction.response.send_message("🛒 The role shop is currently empty.", ephemeral=True)

        lines = []
        select_options = []
        for it in items[:25]:
            rid = int(it["role_id"])
            r_obj = interaction.guild.get_role(rid)
            r_name = r_obj.name if r_obj else f"Role {rid}"
            dur = f"⏳ {int(it['duration_days'])}d rental" if it.get("duration_days") else "👑 Permanent"
            desc = f" — *{it['description']}*" if it.get("description") else ""
            lines.append(f"• <@&{rid}> — **{int(it['price']):,}** coins • {dur}{desc}")
            select_options.append(
                discord.SelectOption(
                    label=r_name[:100],
                    value=str(rid),
                    description=f"{int(it['price']):,} coins • {'Timed' if it.get('duration_days') else 'Permanent'}"[:100],
                )
            )

        embed = discord.Embed(
            title=f"🛒 {interaction.guild.name} Role Shop",
            description="\n".join(lines),
            color=0x2ECC71,
        )
        view = ShopBrowseView(self.bot, gid, items)
        view.select_role.options = select_options
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @app_commands.command(name="buy", description="Purchase a role from the server shop")
    @app_commands.guild_only()
    async def buy_cmd(self, interaction: discord.Interaction, role: discord.Role):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        await self.process_role_purchase(interaction, role.id)

    @app_commands.command(name="economy-rates", description="Admin: Configure study coin rates, multipliers, task caps & daily goal bonus")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_guild=True)
    async def economy_rates_cmd(
        self,
        interaction: discord.Interaction,
        coins_per_hour: app_commands.Range[int, 0, 10000] = 100,
        cam_ss_multiplier: app_commands.Range[float, 1.0, 5.0] = 1.25,
        task_create_coins: app_commands.Range[int, 0, 1000] = 10,
        task_complete_coins: app_commands.Range[int, 0, 1000] = 25,
        daily_goal_hours: app_commands.Range[float, 0.25, 24.0] = 2.0,
        daily_goal_bonus_coins: app_commands.Range[int, 0, 10000] = 150,
        streak_freeze_price: app_commands.Range[int, 10, 50000] = 300,
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        gid = interaction.guild.id
        await db.update_guild_setting(gid, "coins_per_hour", int(coins_per_hour))
        await db.update_guild_setting(gid, "cam_ss_multiplier", round(float(cam_ss_multiplier), 2))
        await db.update_guild_setting(gid, "task_create_coins", int(task_create_coins))
        await db.update_guild_setting(gid, "task_complete_coins", int(task_complete_coins))
        await db.update_guild_setting(gid, "daily_goal_hours", round(float(daily_goal_hours), 2))
        await db.update_guild_setting(gid, "daily_goal_bonus_coins", int(daily_goal_bonus_coins))
        await db.update_guild_setting(gid, "streak_freeze_price", int(streak_freeze_price))

        await interaction.response.send_message(
            f"✅ Updated economy rates: **{coins_per_hour}** coins/h (`{cam_ss_multiplier}x` Cam/SS), "
            f"**+{task_create_coins}** task add / **+{task_complete_coins}** task complete, "
            f"**{daily_goal_hours:g}h** daily goal (`+{daily_goal_bonus_coins}` coins), freeze price **{streak_freeze_price}**.",
            ephemeral=True,
        )


# ==============================================================================
# SECTION 8: STREAKS COG
# ==============================================================================

class StreaksCog(commands.Cog, name="Study Streaks"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="streak", description="View your or another member's daily IST study streak and Streak Freezes")
    @app_commands.guild_only()
    async def streak_cmd(self, interaction: discord.Interaction, member: Optional[discord.Member] = None):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        target = member or interaction.user
        gid = interaction.guild.id
        st = await db.get_user_streak(gid, target.id)
        settings = await db.get_guild_settings(gid)
        min_mins = int(settings.get("streak_min_minutes", 30))

        embed = discord.Embed(title=f"🔥 Study Streak — {target.display_name}", color=0xE67E22)
        embed.set_thumbnail(url=target.display_avatar.url)
        embed.add_field(name="Current Streak", value=f"**{int(st['current_streak'])}** day(s)", inline=True)
        embed.add_field(name="Longest Streak", value=f"**{int(st['longest_streak'])}** day(s)", inline=True)
        embed.add_field(name="Streak Freezes", value=f"🛡️ **{int(st.get('freeze_count', 0))}**", inline=True)
        embed.set_footer(text=f"Daily Requirement: {min_mins}m in tracked VCs • Resets 00:00 IST")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="streak-config", description="Admin: Configure minimum daily study minutes and streak role reward")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_guild=True)
    async def streak_config_cmd(
        self,
        interaction: discord.Interaction,
        min_minutes: app_commands.Range[int, 1, 1440] = 30,
        streak_role: Optional[discord.Role] = None,
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        gid = interaction.guild.id
        await db.update_guild_setting(gid, "streak_min_minutes", int(min_minutes))
        await db.update_guild_setting(gid, "streak_role_id", streak_role.id if streak_role else None)
        role_txt = streak_role.mention if streak_role else "None"
        await interaction.response.send_message(
            f"✅ Streak requirement set to **{int(min_minutes)} minute(s)**/day (IST) • Streak Role: {role_txt}.",
            ephemeral=True,
        )


# ==============================================================================
# SECTION 9: TEMPVOICE DYNAMIC ROOMS COG
# ==============================================================================

def _build_tempvoice_panel_embed(
    channel: discord.VoiceChannel,
    owner_id: int,
    chat_locked: bool,
    vc_locked: bool = False,
) -> discord.Embed:
    chat_status = "🔒 Locked (Send Messages Disabled)" if chat_locked else "💬 Unlocked (Members Can Chat)"
    room_status = "🔒 Locked" if vc_locked else "🔓 Open"
    user_limit_txt = f"{channel.user_limit} users" if channel.user_limit > 0 else "Unlimited"

    embed = discord.Embed(
        title=f"🎙️ Room Controls — {channel.name}",
        description=(
            f"**Room Owner:** <@{owner_id}>\n"
            f"**Voice Access:** {room_status} • **User Limit:** `{user_limit_txt}`\n"
            f"**VC Chat Status:** {chat_status}\n\n"
            "Use the buttons below to manage your temporary voice channel and its built-in chat."
        ),
        color=0x5865F2,
    )
    embed.set_footer(text="TempVoice Room Controls")
    return embed


def _build_tempvoice_overwrites(
    guild: discord.Guild,
    owner: discord.Member,
    chat_locked: bool = False,
) -> dict[discord.abc.Snowflake, discord.PermissionOverwrite]:
    overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=True,
            connect=True,
            read_message_history=True,
            send_messages=False if chat_locked else True,
        ),
        owner: discord.PermissionOverwrite(
            view_channel=True,
            connect=True,
            manage_channels=True,
            move_members=True,
            read_message_history=True,
            send_messages=True,
        ),
    }
    if guild.me:
        overwrites[guild.me] = discord.PermissionOverwrite(
            view_channel=True,
            connect=True,
            manage_channels=True,
            manage_roles=True,
            move_members=True,
            read_message_history=True,
            send_messages=True,
        )
    return overwrites


async def _ensure_vc_chat_and_history_permissions(
    channel: discord.VoiceChannel,
    owner: Optional[discord.Member],
    chat_locked: bool,
):
    guild = channel.guild
    default_ow = channel.overwrites_for(guild.default_role)
    default_ow.view_channel = True if default_ow.view_channel is None else default_ow.view_channel
    default_ow.read_message_history = True
    default_ow.send_messages = False if chat_locked else True
    await channel.set_permissions(guild.default_role, overwrite=default_ow, reason="Sync TempVoice chat permissions")

    if owner:
        owner_ow = channel.overwrites_for(owner)
        owner_ow.view_channel = True
        owner_ow.connect = True
        owner_ow.read_message_history = True
        owner_ow.send_messages = True
        await channel.set_permissions(owner, overwrite=owner_ow, reason="Ensure TempVoice owner chat & history access")

    if guild.me:
        bot_ow = channel.overwrites_for(guild.me)
        bot_ow.view_channel = True
        bot_ow.read_message_history = True
        bot_ow.send_messages = True
        await channel.set_permissions(guild.me, overwrite=bot_ow, reason="Ensure bot TempVoice chat access")


class TempVoiceControlView(discord.ui.View):
    def __init__(self, bot: commands.Bot):
        super().__init__(timeout=None)
        self.bot = bot

    async def _resolve_room_context(
        self, interaction: discord.Interaction, require_owner: bool = True
    ) -> Optional[tuple[discord.VoiceChannel, dict, discord.Member]]:
        if not interaction.guild:
            await interaction.response.send_message("❌ Use this control inside a server.", ephemeral=True)
            return None

        member = (
            interaction.user
            if isinstance(interaction.user, discord.Member)
            else interaction.guild.get_member(interaction.user.id)
        )
        if not member:
            await interaction.response.send_message("❌ Could not resolve your server member profile.", ephemeral=True)
            return None

        target_vc: Optional[discord.VoiceChannel] = None
        if isinstance(interaction.channel, discord.VoiceChannel):
            target_vc = interaction.channel
        elif member.voice and isinstance(member.voice.channel, discord.VoiceChannel):
            target_vc = member.voice.channel

        if not target_vc:
            await interaction.response.send_message(
                "❌ Join a temporary voice channel (or click from inside your TempVoice room) first.",
                ephemeral=True,
            )
            return None

        room = await db.get_temp_voice_room(target_vc.id)
        if not room:
            await interaction.response.send_message(
                "❌ This channel is no longer registered as an active TempVoice room.",
                ephemeral=True,
            )
            return None

        if require_owner and int(room["owner_id"]) != member.id:
            await interaction.response.send_message(
                f"❌ Only the room owner (<@{room['owner_id']}>) can use this control.",
                ephemeral=True,
            )
            return None

        return target_vc, room, member

    @discord.ui.button(
        label="Toggle Chat",
        style=discord.ButtonStyle.primary,
        emoji="💬",
        custom_id="ink_tempvoice_toggle_chat",
    )
    async def toggle_chat_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        ctx = await self._resolve_room_context(interaction, require_owner=True)
        if not ctx:
            return
        ch, room, owner = ctx

        current_locked = bool(room.get("chat_locked"))
        new_locked = not current_locked

        try:
            await db.set_temp_voice_chat_locked(ch.id, new_locked)
            await _ensure_vc_chat_and_history_permissions(ch, owner, new_locked)
        except discord.Forbidden:
            return await interaction.response.send_message(
                "❌ I don't have **Manage Channels / Manage Permissions** in this room to toggle VC chat.",
                ephemeral=True,
            )
        except discord.HTTPException as exc:
            return await interaction.response.send_message(
                f"❌ Could not update VC chat permissions: `{exc}`",
                ephemeral=True,
            )

        vc_locked = ch.overwrites_for(interaction.guild.default_role).connect is False
        updated_embed = _build_tempvoice_panel_embed(
            ch,
            owner_id=int(room["owner_id"]),
            chat_locked=new_locked,
            vc_locked=vc_locked,
        )

        if interaction.message and interaction.message.channel.id == ch.id:
            try:
                await interaction.message.edit(embed=updated_embed, view=self)
            except discord.HTTPException:
                pass

        status_text = (
            f"🔒 **VC Chat Disabled** for {ch.mention} — members can still view & read history, but cannot send messages."
            if new_locked
            else f"💬 **VC Chat Enabled** for {ch.mention} — members can send messages in this VC's chat again."
        )
        await interaction.response.send_message(status_text, ephemeral=True)

    @discord.ui.button(
        label="Lock / Unlock VC",
        style=discord.ButtonStyle.secondary,
        emoji="🔒",
        custom_id="ink_tempvoice_lock_vc",
    )
    async def lock_vc_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        ctx = await self._resolve_room_context(interaction, require_owner=True)
        if not ctx:
            return
        ch, room, owner = ctx
        guild = interaction.guild

        everyone_ow = ch.overwrites_for(guild.default_role)
        target_connect = False if everyone_ow.connect is not False else True
        everyone_ow.connect = target_connect
        everyone_ow.view_channel = True if everyone_ow.view_channel is None else everyone_ow.view_channel
        everyone_ow.read_message_history = True

        try:
            await ch.set_permissions(guild.default_role, overwrite=everyone_ow, reason="Toggle TempVoice room lock")
            await _ensure_vc_chat_and_history_permissions(ch, owner, bool(room.get("chat_locked")))
        except discord.Forbidden:
            return await interaction.response.send_message(
                "❌ Missing permissions to lock/unlock this voice channel.",
                ephemeral=True,
            )
        except discord.HTTPException as exc:
            return await interaction.response.send_message(f"❌ Failed to update room lock: `{exc}`", ephemeral=True)

        vc_locked = not target_connect
        updated_embed = _build_tempvoice_panel_embed(
            ch,
            owner_id=int(room["owner_id"]),
            chat_locked=bool(room.get("chat_locked")),
            vc_locked=vc_locked,
        )
        if interaction.message and interaction.message.channel.id == ch.id:
            try:
                await interaction.message.edit(embed=updated_embed, view=self)
            except discord.HTTPException:
                pass

        await interaction.response.send_message(
            f"{'🔒 Locked' if vc_locked else '🔓 Unlocked'} voice access for {ch.mention}.",
            ephemeral=True,
        )

    @discord.ui.button(
        label="Refresh Panel",
        style=discord.ButtonStyle.secondary,
        emoji="🔄",
        custom_id="ink_tempvoice_refresh_panel",
    )
    async def refresh_panel_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        ctx = await self._resolve_room_context(interaction, require_owner=False)
        if not ctx:
            return
        ch, room, owner = ctx
        chat_locked = bool(room.get("chat_locked"))
        vc_locked = ch.overwrites_for(interaction.guild.default_role).connect is False
        try:
            await _ensure_vc_chat_and_history_permissions(ch, owner, chat_locked)
        except discord.HTTPException:
            pass
        embed = _build_tempvoice_panel_embed(ch, owner_id=int(room["owner_id"]), chat_locked=chat_locked, vc_locked=vc_locked)
        await interaction.response.send_message(embed=embed, view=self, ephemeral=True)


class TempVoiceCog(commands.Cog, name="TempVoice"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def send_tempvoice_panel(
        self,
        channel: discord.VoiceChannel,
        owner: discord.Member,
        chat_locked: bool = False,
        ping_owner: bool = True,
    ):
        vc_locked = channel.overwrites_for(channel.guild.default_role).connect is False
        embed = _build_tempvoice_panel_embed(channel, owner_id=owner.id, chat_locked=chat_locked, vc_locked=vc_locked)
        content = f"🎙️ {owner.mention}" if ping_owner else None
        try:
            await channel.send(content=content, embed=embed, view=TempVoiceControlView(self.bot))
        except discord.HTTPException:
            pass

    async def cleanup_empty_temp_vcs_on_startup(self):
        rooms = await db.get_all_temp_voice_rooms()
        for r in rooms:
            guild = self.bot.get_guild(int(r["guild_id"]))
            ch = guild.get_channel(int(r["channel_id"])) if guild else None
            if not ch or not isinstance(ch, discord.VoiceChannel):
                await db.delete_temp_voice_room(int(r["channel_id"]))
                continue
            if len([m for m in ch.members if not m.bot]) == 0:
                await db.delete_temp_voice_room(ch.id)
                try:
                    await ch.delete(reason="Empty TempVoice cleanup on startup")
                except discord.HTTPException:
                    pass

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        if member.bot or not member.guild:
            return
        guild = member.guild
        settings = await db.get_guild_settings(guild.id)

        if after.channel and settings.get("tempvoice_creator_id") and after.channel.id == int(settings["tempvoice_creator_id"]):
            category = (
                guild.get_channel(int(settings["tempvoice_category_id"]))
                if settings.get("tempvoice_category_id")
                else after.channel.category
            )
            tpl = settings.get("tempvoice_name_template") or "{user}'s Room"
            room_name = tpl.replace("{user}", member.display_name)[:100]
            limit = int(settings.get("tempvoice_default_limit", 0))
            overwrites = _build_tempvoice_overwrites(guild, member, chat_locked=False)
            try:
                new_vc = await guild.create_voice_channel(
                    name=room_name,
                    category=category if isinstance(category, discord.CategoryChannel) else None,
                    user_limit=limit,
                    overwrites=overwrites,
                    reason=f"TempVoice created for {member}",
                )
                await member.move_to(new_vc, reason="Moved to newly created TempVoice room")
                await db.register_temp_voice_room(new_vc.id, guild.id, member.id)
                await self.send_tempvoice_panel(new_vc, member, chat_locked=False, ping_owner=True)
            except discord.HTTPException:
                pass

        if before.channel and isinstance(before.channel, discord.VoiceChannel):
            room = await db.get_temp_voice_room(before.channel.id)
            if room and len([m for m in before.channel.members if not m.bot]) == 0:
                await db.delete_temp_voice_room(before.channel.id)
                settings = await db.get_guild_settings(guild.id)
                ut_temp = [int(cid) for cid in (settings.get("untracked_temp_vcs") or [])]
                if before.channel.id in ut_temp:
                    await db.update_guild_setting(
                        guild.id, "untracked_temp_vcs", [cid for cid in ut_temp if cid != before.channel.id]
                    )
                try:
                    await before.channel.delete(reason="TempVoice room became empty")
                except discord.HTTPException:
                    pass

    @app_commands.command(name="tempvoice-setup", description="Admin: Configure Join-to-Create TempVoice hub channel")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_guild=True)
    async def tempvoice_setup_cmd(
        self,
        interaction: discord.Interaction,
        hub_channel: discord.VoiceChannel,
        category: Optional[discord.CategoryChannel] = None,
        name_template: str = "{user}'s Room",
        default_limit: app_commands.Range[int, 0, 99] = 0,
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        gid = interaction.guild.id
        await db.update_guild_setting(gid, "tempvoice_creator_id", hub_channel.id)
        await db.update_guild_setting(gid, "tempvoice_category_id", category.id if category else None)
        await db.update_guild_setting(gid, "tempvoice_name_template", name_template[:90])
        await db.update_guild_setting(gid, "tempvoice_default_limit", int(default_limit))
        await interaction.response.send_message(
            f"✅ TempVoice Hub set to {hub_channel.mention}! Controls will post directly inside each newly created TempVoice room.",
            ephemeral=True,
        )


# ==============================================================================
# SECTION 10: MULTI-VC ROOM POMODORO & TASKS COG
# ==============================================================================

class TaskActionModal(discord.ui.Modal):
    task_id_input = discord.ui.TextInput(
        label="Task ID (leave blank for top unfinished task)",
        required=False,
        max_length=10,
    )

    def __init__(self, mode: str):
        super().__init__(title="Complete Task" if mode == "complete" else "Delete Task")
        self.mode = mode

    async def on_submit(self, interaction: discord.Interaction):
        if not interaction.guild:
            return
        tasks_list = await db.get_tasks(interaction.guild.id, interaction.user.id)
        raw = self.task_id_input.value.strip()
        if raw:
            if not raw.isdigit():
                return await interaction.response.send_message("❌ Task ID must be a number.", ephemeral=True)
            tid = int(raw)
        else:
            unfinished = [t for t in tasks_list if not t["completed"]]
            target_t = unfinished[0] if unfinished else (tasks_list[0] if tasks_list else None)
            if not target_t:
                return await interaction.response.send_message("ℹ️ No tasks found.", ephemeral=True)
            tid = int(target_t["id"])

        if self.mode == "complete":
            ok, item, first_paid = await db.complete_task(interaction.guild.id, interaction.user.id, tid)
            if not ok:
                return await interaction.response.send_message(f"❌ Task `#{tid}` not found.", ephemeral=True)
            earned = await db.reward_task_action(interaction.guild.id, interaction.user.id, "complete") if first_paid else 0
            bonus_txt = f" (+{earned} coins)" if earned > 0 else ""
            await interaction.response.send_message(f"✅ Completed task `#{tid}`: **{item['title']}**{bonus_txt}!", ephemeral=True)
        else:
            ok = await db.delete_task(interaction.guild.id, interaction.user.id, tid)
            if not ok:
                return await interaction.response.send_message(f"❌ Task `#{tid}` not found.", ephemeral=True)
            await interaction.response.send_message(f"🗑️ Deleted task `#{tid}`.", ephemeral=True)


class TaskListView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="✅ Complete", style=discord.ButtonStyle.success, custom_id="task_board_complete")
    async def complete_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(TaskActionModal("complete"))

    @discord.ui.button(label="🗑️ Delete", style=discord.ButtonStyle.danger, custom_id="task_board_delete")
    async def delete_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(TaskActionModal("delete"))


class PomodoroSettingsView(discord.ui.View):
    """Ephemeral per-user Pomodoro mention toggle (default ON, no accountability toggle)."""

    def __init__(self, guild_id: int, user_id: int, enabled: bool):
        super().__init__(timeout=120)
        self.guild_id = guild_id
        self.user_id = user_id
        self.enabled = enabled
        self._sync_button()

    def _sync_button(self):
        self.toggle_mentions_btn.label = "On" if self.enabled else "Off"
        self.toggle_mentions_btn.style = discord.ButtonStyle.success if self.enabled else discord.ButtonStyle.danger
        self.toggle_mentions_btn.emoji = "🔔" if self.enabled else "🔕"

    @discord.ui.button(label="On", style=discord.ButtonStyle.success, emoji="🔔")
    async def toggle_mentions_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            return await interaction.response.send_message(
                "ℹ️ Run `/pomodoro action:Settings` to change your own timer settings.", ephemeral=True
            )
        self.enabled = await db.toggle_pomodoro_mentions(self.guild_id, self.user_id)
        self._sync_button()
        embed = PomodoroTasksCog.build_pomodoro_settings_embed(self.enabled)
        await interaction.response.edit_message(embed=embed, view=self)


class PomodoroTasksCog(commands.Cog, name="Pomodoro & Tasks"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.room_timers: dict[tuple[int, int], dict] = {}

    def cog_unload(self):
        for state in self.room_timers.values():
            task = state.get("task")
            if task and not task.done():
                task.cancel()

    @staticmethod
    def build_pomodoro_settings_embed(mentions_enabled: bool) -> discord.Embed:
        state_txt = (
            "ON — You will be pinged in VC chat on work/break switches"
            if mentions_enabled
            else "OFF — Silent mode (no timer pings)"
        )
        return discord.Embed(
            title="⏱️ Current Pomodoro Settings",
            description=(
                "Press the button below to change your personal room timer preference:\n\n"
                f"**⏱️ Timer Mentions:** **{state_txt}**\n"
                "*Timer mentions ping members inside the active VC after each work/break session.*"
            ),
            color=0x5865F2,
        )

    @staticmethod
    def _resolve_target_room_channel(interaction: discord.Interaction) -> discord.abc.Messageable:
        if isinstance(interaction.user, discord.Member) and interaction.user.voice and interaction.user.voice.channel:
            return interaction.user.voice.channel
        return interaction.channel

    async def _cleanup_room_messages(self, state: dict):
        channel = state.get("channel")
        msg_ids = list(state.get("message_ids") or [])
        state["message_ids"] = []
        if not channel or not msg_ids:
            return
        for mid in msg_ids:
            try:
                msg = await channel.fetch_message(mid)
                await msg.delete()
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass

    async def _build_vc_mentions(self, guild: discord.Guild, room_channel: discord.abc.GuildChannel) -> str:
        if not isinstance(room_channel, discord.VoiceChannel):
            return ""
        mentions = []
        for m in room_channel.members:
            if m.bot:
                continue
            if await db.get_pomodoro_mentions_enabled(guild.id, m.id):
                mentions.append(m.mention)
        return " ".join(mentions)

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        if member.bot or not member.guild or not before.channel:
            return
        if after.channel == before.channel:
            return
        key = (member.guild.id, before.channel.id)
        state = self.room_timers.get(key)
        if state and len([m for m in before.channel.members if not m.bot]) == 0:
            self.room_timers.pop(key, None)
            task = state.get("task")
            if task and not task.done():
                task.cancel()
            await self._cleanup_room_messages(state)

    @app_commands.command(name="pomodoro", description="Start, stop, or configure Study-Together-style room Pomodoro timers")
    @app_commands.guild_only()
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Start Room Timer", value="start"),
            app_commands.Choice(name="Stop Room Timer", value="stop"),
            app_commands.Choice(name="Settings (Toggle Timer Mentions)", value="settings"),
        ]
    )
    async def pomodoro_cmd(
        self,
        interaction: discord.Interaction,
        action: str,
        focus_minutes: app_commands.Range[int, 1, 180] = 25,
        break_minutes: app_commands.Range[int, 1, 60] = 5,
        cycles: app_commands.Range[int, 0, 20] = 0,
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        guild = interaction.guild
        if action == "settings":
            enabled = await db.get_pomodoro_mentions_enabled(guild.id, interaction.user.id)
            embed = self.build_pomodoro_settings_embed(enabled)
            view = PomodoroSettingsView(guild.id, interaction.user.id, enabled)
            return await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

        target_channel = self._resolve_target_room_channel(interaction)
        key = (guild.id, target_channel.id)

        if action == "stop":
            state = self.room_timers.pop(key, None)
            if not state:
                return await interaction.response.send_message(
                    f"ℹ️ There is no active Pomodoro timer running in {target_channel.mention}.", ephemeral=True
                )
            task = state.get("task")
            if task and not task.done():
                task.cancel()
            completed_sessions = state.get("session_num", 1)
            await interaction.response.defer(ephemeral=True)
            await self._cleanup_room_messages(state)
            stop_embed = discord.Embed(
                title="✅ Timer stopped",
                description=f"Timer stopped for {target_channel.mention} after **{completed_sessions}** session(s) • VC chat cleaned!",
                color=0x57F287,
            )
            await interaction.followup.send(embed=stop_embed, ephemeral=True)
            return

        if key in self.room_timers:
            return await interaction.response.send_message(
                f"⚠️ A Pomodoro timer is already running in {target_channel.mention}! Run `/pomodoro action:Stop` first.",
                ephemeral=True,
            )

        end_ts = int((datetime.datetime.now(UTC) + datetime.timedelta(minutes=focus_minutes)).timestamp())
        start_embed = discord.Embed(
            title="🍅 New study session started",
            description=(
                f"Focus timer: **{focus_minutes} minutes** work - **{break_minutes} minutes** break\n\n"
                f"➡️ **[WORK] Next break will be <t:{end_ts}:R>**"
            ),
            color=0xE74C3C,
        )
        start_embed.set_footer(text="Good luck! | Session 1 • Do not change the timer without permission of others")

        await interaction.response.defer(ephemeral=True)
        first_msg = await target_channel.send(embed=start_embed)

        state = {
            "channel": target_channel,
            "message_ids": [first_msg.id],
            "session_num": 1,
            "task": None,
        }
        self.room_timers[key] = state

        await interaction.followup.send(
            f"🍅 Started room Pomodoro in {target_channel.mention} (`{focus_minutes}m` work / `{break_minutes}m` break). "
            "All timer messages will auto-clean when stopped!",
            ephemeral=True,
        )

        async def run_room_pomodoro():
            session_num = 1
            try:
                while True:
                    await asyncio.sleep(focus_minutes * 60)
                    if key not in self.room_timers:
                        break
                    if cycles > 0 and session_num >= cycles:
                        pings = await self._build_vc_mentions(guild, target_channel)
                        done_embed = discord.Embed(
                            title="🎉 All Pomodoro sessions complete!",
                            description=f"Completed **{session_num}** focus session(s) in {target_channel.mention}!",
                            color=0x57F287,
                        )
                        m = await target_channel.send(content=pings or None, embed=done_embed)
                        state["message_ids"].append(m.id)
                        await asyncio.sleep(15)
                        break

                    b_end = int((datetime.datetime.now(UTC) + datetime.timedelta(minutes=break_minutes)).timestamp())
                    pings = await self._build_vc_mentions(guild, target_channel)
                    brk_embed = discord.Embed(
                        title=f"☕ Break Time! (Session {session_num} Complete)",
                        description=(
                            f"Take a **{break_minutes} minute** breather!\n\n"
                            f"➡️ **[BREAK] Next work session starts <t:{b_end}:R>**"
                        ),
                        color=0x3498DB,
                    )
                    brk_embed.set_footer(text=f"Session {session_num} • Toggle pings anytime via /pomodoro action:Settings")
                    b_msg = await target_channel.send(content=pings or None, embed=brk_embed)
                    state["message_ids"].append(b_msg.id)

                    await asyncio.sleep(break_minutes * 60)
                    if key not in self.room_timers:
                        break

                    session_num += 1
                    state["session_num"] = session_num
                    f_end = int((datetime.datetime.now(UTC) + datetime.timedelta(minutes=focus_minutes)).timestamp())
                    pings = await self._build_vc_mentions(guild, target_channel)
                    wrk_embed = discord.Embed(
                        title=f"🍅 Back to Work! (Session {session_num})",
                        description=(
                            f"Focus timer: **{focus_minutes} minutes** work - **{break_minutes} minutes** break\n\n"
                            f"➡️ **[WORK] Next break will be <t:{f_end}:R>**"
                        ),
                        color=0xE74C3C,
                    )
                    wrk_embed.set_footer(text=f"Good luck! | Session {session_num} • Do not change the timer without permission of others")
                    w_msg = await target_channel.send(content=pings or None, embed=wrk_embed)
                    state["message_ids"].append(w_msg.id)
            except asyncio.CancelledError:
                pass
            finally:
                if self.room_timers.get(key) is state:
                    self.room_timers.pop(key, None)
                    await self._cleanup_room_messages(state)

        state["task"] = asyncio.create_task(run_room_pomodoro())

    @app_commands.command(name="task", description="Manage your personal study task board (add, list, complete, delete, clear)")
    @app_commands.guild_only()
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Add Task", value="add"),
            app_commands.Choice(name="List Task Board", value="list"),
            app_commands.Choice(name="Complete Task", value="complete"),
            app_commands.Choice(name="Delete Task", value="delete"),
            app_commands.Choice(name="Clear Completed Tasks", value="clear"),
        ]
    )
    async def task_cmd(
        self,
        interaction: discord.Interaction,
        action: str = "list",
        title: Optional[str] = None,
        due: Optional[str] = None,
        task_id: Optional[int] = None,
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        gid = interaction.guild.id
        uid = interaction.user.id

        if action == "add":
            if not title or not title.strip():
                return await interaction.response.send_message("❌ Provide a `title` for your task.", ephemeral=True)
            tid = await db.add_task(gid, uid, title.strip()[:200], (due or "").strip()[:60])
            earned = await db.reward_task_action(gid, uid, "create")
            bonus = f" (+{earned} coins)" if earned > 0 else ""
            return await interaction.response.send_message(
                f"📝 Added task `#{tid}`: **{title.strip()}**{bonus}", ephemeral=True
            )

        if action == "complete":
            if task_id is None:
                return await interaction.response.send_message("❌ Provide `task_id` to complete.", ephemeral=True)
            ok, item, first_paid = await db.complete_task(gid, uid, int(task_id))
            if not ok:
                return await interaction.response.send_message(f"❌ Task `#{task_id}` not found.", ephemeral=True)
            earned = await db.reward_task_action(gid, uid, "complete") if first_paid else 0
            return await interaction.response.send_message(
                f"✅ Completed `#{task_id}`: **{item['title']}**{f' (+{earned} coins)' if earned > 0 else ''}!", ephemeral=True
            )

        if action == "delete":
            if task_id is None:
                return await interaction.response.send_message("❌ Provide `task_id` to delete.", ephemeral=True)
            ok = await db.delete_task(gid, uid, int(task_id))
            return await interaction.response.send_message(
                f"🗑️ Deleted task `#{task_id}`." if ok else f"❌ Task `#{task_id}` not found.", ephemeral=True
            )

        if action == "clear":
            cnt = await db.clear_completed_tasks(gid, uid)
            return await interaction.response.send_message(f"🧹 Cleared **{cnt}** completed task(s).", ephemeral=True)

        rows = await db.get_tasks(gid, uid)
        if not rows:
            return await interaction.response.send_message(
                "📭 Your task board is empty! Add one with `/task action:Add title:...`.", ephemeral=True
            )
        lines = []
        for r in rows[:25]:
            chk = "✅" if r["completed"] else "⬜"
            t_txt = f"~~{r['title']}~~" if r["completed"] else f"**{r['title']}**"
            due_txt = f" • *Due: {r['due_text']}*" if r.get("due_text") else ""
            lines.append(f"{chk} `#{r['id']}` {t_txt}{due_txt}")

        embed = discord.Embed(
            title=f"📋 Study Task Board — {interaction.user.display_name}",
            description="\n".join(lines),
            color=0x5865F2,
        )
        await interaction.response.send_message(embed=embed, view=TaskListView(), ephemeral=True)


# ==============================================================================
# SECTION 11: FOCUS DIARIES COG
# ==============================================================================

class DiaryEntryModal(discord.ui.Modal, title="Log Focus Diary Entry"):
    win_today = discord.ui.TextInput(
        label="Today's Focus Win / Reflection",
        style=discord.TextStyle.paragraph,
        max_length=1500,
        required=True,
    )
    mood_and_plan = discord.ui.TextInput(
        label="Mood & Tomorrow's #1 Priority",
        max_length=400,
        required=False,
    )

    def __init__(self, bot: commands.Bot):
        super().__init__()
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction):
        if not interaction.guild:
            return
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        member = interaction.user if isinstance(interaction.user, discord.Member) else guild.get_member(interaction.user.id)
        if not member:
            return await interaction.followup.send("❌ Could not resolve server member.", ephemeral=True)
        settings = await db.get_guild_settings(guild.id)
        forum = guild.get_channel(int(settings["diary_forum_id"])) if settings.get("diary_forum_id") else None
        if not isinstance(forum, discord.ForumChannel):
            return await interaction.followup.send("❌ Focus Diaries forum is not configured.", ephemeral=True)

        diary = await db.get_user_diary(guild.id, member.id)
        thread = guild.get_thread(int(diary["thread_id"])) if diary else None
        if thread is None and diary:
            try:
                fetched = await guild.fetch_channel(int(diary["thread_id"]))
                if isinstance(fetched, discord.Thread):
                    thread = fetched
            except discord.HTTPException:
                thread = None

        if thread is None:
            created = await forum.create_thread(
                name=f"📔 {member.display_name}'s Focus Diary",
                content=f"Welcome to your personal Focus Diary, {member.mention}! Use `/diary` anytime to log entries.",
            )
            thread = created.thread if hasattr(created, "thread") else created
            await db.upsert_user_diary(guild.id, member.id, thread.id)

        if thread.archived:
            try:
                await thread.edit(archived=False)
            except discord.HTTPException:
                pass

        today_ist = get_ist_date_str()
        res = await db.record_diary_entry(guild.id, member.id, today_ist, int(settings.get("diary_coins_reward", 35)))

        entry_embed = discord.Embed(
            title=f"📔 Entry #{res['entry_count']} — {today_ist} IST",
            description=self.win_today.value.strip(),
            color=0x9B59B6,
        )
        if self.mood_and_plan.value.strip():
            entry_embed.add_field(name="🎯 Mood & Tomorrow's #1", value=self.mood_and_plan.value.strip(), inline=False)
        entry_embed.set_footer(text=f"Diary Streak: {res['diary_streak']}d • {member.display_name}")

        await thread.send(content=member.mention, embed=entry_embed)
        coins_msg = f" (+**{res['coins_awarded']}** coins!)" if res["coins_awarded"] > 0 else ""
        await interaction.followup.send(
            f"✅ Logged your Focus Diary entry in {thread.mention}{coins_msg}!", ephemeral=True
        )


class DiaryControlView(discord.ui.View):
    def __init__(self, bot: commands.Bot):
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(label="✍️ Write Entry", style=discord.ButtonStyle.primary, custom_id="diary_write_entry")
    async def write_entry_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(DiaryEntryModal(self.bot))


class FocusDiariesCog(commands.Cog, name="Focus Diaries"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="diary", description="Open your personal Focus Diary thread or log a reflection entry")
    @app_commands.guild_only()
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Write Entry (Modal)", value="write"),
            app_commands.Choice(name="Open / Create My Diary Thread", value="open"),
            app_commands.Choice(name="Configure Diary Forum (Admin)", value="setup"),
        ]
    )
    async def diary_cmd(
        self,
        interaction: discord.Interaction,
        action: str = "write",
        forum_channel: Optional[discord.ForumChannel] = None,
        reward_coins: app_commands.Range[int, 0, 500] = 35,
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        gid = interaction.guild.id
        if action == "setup":
            if not interaction.user.guild_permissions.manage_guild:
                return await interaction.response.send_message("❌ Manage Server permission required.", ephemeral=True)
            if not forum_channel:
                return await interaction.response.send_message("❌ Specify a `forum_channel`.", ephemeral=True)
            await db.update_guild_setting(gid, "diary_forum_id", forum_channel.id)
            await db.update_guild_setting(gid, "diary_coins_reward", int(reward_coins))
            return await interaction.response.send_message(
                f"✅ Focus Diaries forum set to {forum_channel.mention} (`+{reward_coins}` coins/day).", ephemeral=True
            )

        if action == "write":
            return await interaction.response.send_modal(DiaryEntryModal(self.bot))

        settings = await db.get_guild_settings(gid)
        forum = interaction.guild.get_channel(int(settings["diary_forum_id"])) if settings.get("diary_forum_id") else None
        if not isinstance(forum, discord.ForumChannel):
            return await interaction.response.send_message("❌ Focus Diaries forum not configured yet.", ephemeral=True)

        member = interaction.user if isinstance(interaction.user, discord.Member) else interaction.guild.get_member(interaction.user.id)
        if not member:
            return await interaction.response.send_message("❌ Could not resolve server member.", ephemeral=True)
        diary = await db.get_user_diary(gid, member.id)
        thread = interaction.guild.get_thread(int(diary["thread_id"])) if diary else None
        if thread is None:
            created = await forum.create_thread(
                name=f"📔 {member.display_name}'s Focus Diary",
                content=f"Welcome to your personal Focus Diary, {member.mention}!",
                view=DiaryControlView(self.bot),
            )
            thread = created.thread if hasattr(created, "thread") else created
            await db.upsert_user_diary(gid, member.id, thread.id)

        await interaction.response.send_message(
            f"📔 Your Focus Diary thread is {thread.mention}!", view=DiaryControlView(self.bot), ephemeral=True
        )


# ==============================================================================
# SECTION 12: ANNOUNCEMENTS, MIMU/DISCOHOOK EMBED STUDIO & INFO-HUB COG
# ==============================================================================

def build_embed_from_dict(data: dict) -> discord.Embed:
    title = (data.get("title") or "").strip() or None
    desc = (data.get("description") or "").strip() or None
    color = int(data.get("color", 0x5865F2))
    embed = discord.Embed(title=title, description=desc, color=color)
    footer = (data.get("footer") or "").strip()
    if footer:
        embed.set_footer(text=footer)
    thumb = (data.get("thumbnail") or "").strip()
    if thumb.startswith("http"):
        embed.set_thumbnail(url=thumb)
    image = (data.get("image") or "").strip()
    if image.startswith("http"):
        embed.set_image(url=image)
    for field in data.get("fields") or []:
        fname = str(field.get("name", "")).strip()
        fval = str(field.get("value", "")).strip()
        if fname and fval:
            embed.add_field(name=fname[:256], value=fval[:1024], inline=bool(field.get("inline", False)))
    return embed


def parse_button_style(style_name: str) -> discord.ButtonStyle:
    mapping = {
        "red": discord.ButtonStyle.danger,
        "danger": discord.ButtonStyle.danger,
        "blue": discord.ButtonStyle.primary,
        "primary": discord.ButtonStyle.primary,
        "blurple": discord.ButtonStyle.primary,
        "green": discord.ButtonStyle.success,
        "success": discord.ButtonStyle.success,
        "grey": discord.ButtonStyle.secondary,
        "gray": discord.ButtonStyle.secondary,
        "secondary": discord.ButtonStyle.secondary,
    }
    return mapping.get((style_name or "").strip().lower(), discord.ButtonStyle.danger)


class AnnouncementModal(discord.ui.Modal, title="Create Server Announcement"):
    ann_title = discord.ui.TextInput(label="Announcement Title", max_length=200, required=True)
    ann_body = discord.ui.TextInput(
        label="Announcement Body (Markdown supported)",
        style=discord.TextStyle.paragraph,
        max_length=3500,
        required=True,
    )
    ann_color = discord.ui.TextInput(label="Hex Color (e.g. #F1C40F)", default="#F1C40F", max_length=10, required=False)
    ann_image = discord.ui.TextInput(label="Banner Image URL (optional)", max_length=300, required=False)
    ann_footer = discord.ui.TextInput(label="Footer Text (optional)", max_length=150, required=False)

    def __init__(self, target_channel: discord.TextChannel, ping_text: str):
        super().__init__()
        self.target_channel = target_channel
        self.ping_text = ping_text

    async def on_submit(self, interaction: discord.Interaction):
        if not interaction.guild:
            return
        await interaction.response.defer(ephemeral=True)
        embed = discord.Embed(
            title=self.ann_title.value.strip(),
            description=self.ann_body.value.strip(),
            color=parse_hex_color(self.ann_color.value, 0xF1C40F),
            timestamp=datetime.datetime.now(UTC),
        )
        img = self.ann_image.value.strip()
        if img.startswith("http"):
            embed.set_image(url=img)
        ftr = self.ann_footer.value.strip()
        if ftr:
            embed.set_footer(text=ftr, icon_url=interaction.guild.icon.url if interaction.guild.icon else None)
        else:
            embed.set_footer(
                text=f"Posted by {interaction.user.display_name}",
                icon_url=interaction.user.display_avatar.url,
            )

        try:
            sent = await self.target_channel.send(
                content=self.ping_text or None,
                embed=embed,
                allowed_mentions=discord.AllowedMentions(everyone=True, roles=True, users=True),
            )
            await interaction.followup.send(
                f"📢 Announcement published in {self.target_channel.mention}! ([Jump to Message]({sent.jump_url}))",
                ephemeral=True,
            )
        except discord.HTTPException as exc:
            await interaction.followup.send(f"❌ Failed to send announcement: `{exc}`", ephemeral=True)


class EmbedPresetModal(discord.ui.Modal, title="Create / Edit Saved Embed Preset"):
    emb_title = discord.ui.TextInput(label="Embed Title (optional)", max_length=256, required=False)
    emb_desc = discord.ui.TextInput(
        label="Embed Description",
        style=discord.TextStyle.paragraph,
        max_length=3800,
        required=True,
    )
    emb_color = discord.ui.TextInput(label="Hex Color (e.g. #5865F2)", default="#5865F2", max_length=10, required=False)
    emb_image = discord.ui.TextInput(label="Banner Image URL (optional)", max_length=300, required=False)
    emb_footer = discord.ui.TextInput(label="Footer Text (optional)", max_length=200, required=False)

    def __init__(self, preset_name: str, existing: Optional[dict] = None, outside_text: str = ""):
        super().__init__()
        self.preset_name = preset_name.strip().lower()
        self.existing = existing
        self.outside_text = outside_text
        if existing and existing.get("embeds_json"):
            first = existing["embeds_json"][0]
            self.emb_title.default = first.get("title", "")
            self.emb_desc.default = first.get("description", "")
            self.emb_color.default = f"#{int(first.get('color', 0x5865F2)):06X}"
            self.emb_image.default = first.get("image", "")
            self.emb_footer.default = first.get("footer", "")

    async def on_submit(self, interaction: discord.Interaction):
        if not interaction.guild:
            return
        await interaction.response.defer(ephemeral=True)
        gid = interaction.guild.id
        embeds_list = list(self.existing.get("embeds_json") or []) if self.existing else []
        buttons_list = list(self.existing.get("buttons_json") or []) if self.existing else []
        outside = self.outside_text or (self.existing.get("outside_text", "") if self.existing else "")

        first_obj = {
            "title": self.emb_title.value.strip(),
            "description": self.emb_desc.value.strip(),
            "color": parse_hex_color(self.emb_color.value, 0x5865F2),
            "image": self.emb_image.value.strip(),
            "footer": self.emb_footer.value.strip(),
            "thumbnail": embeds_list[0].get("thumbnail", "") if embeds_list else "",
            "fields": embeds_list[0].get("fields", []) if embeds_list else [],
        }
        if embeds_list:
            embeds_list[0] = first_obj
        else:
            embeds_list = [first_obj]

        await db.upsert_saved_embed(gid, self.preset_name, embeds_list, buttons_list, outside_text=outside)
        saved = await db.get_saved_embed(gid, self.preset_name)
        await ServerBuilderCog.refresh_posted_embed_if_any(interaction.guild, saved)

        built = [build_embed_from_dict(e) for e in embeds_list]
        view = InfoHubDynamicView(gid, self.preset_name, buttons_list) if buttons_list else None
        await interaction.followup.send(
            content=f"✅ Saved embed preset **`{self.preset_name}`**!",
            embeds=built[:10],
            view=view,
            ephemeral=True,
        )


class EmbedStackExtraModal(discord.ui.Modal, title="Add Extra Stacked Embed Card"):
    emb_title = discord.ui.TextInput(label="Card Title", max_length=256, required=False)
    emb_desc = discord.ui.TextInput(label="Card Description", style=discord.TextStyle.paragraph, max_length=3800, required=True)
    emb_color = discord.ui.TextInput(label="Hex Color (e.g. #9B59B6)", default="#9B59B6", max_length=10, required=False)
    emb_image = discord.ui.TextInput(label="Banner Image URL (optional)", max_length=300, required=False)

    def __init__(self, preset_name: str, existing: dict):
        super().__init__()
        self.preset_name = preset_name
        self.existing = existing

    async def on_submit(self, interaction: discord.Interaction):
        if not interaction.guild:
            return
        await interaction.response.defer(ephemeral=True)
        embeds_list = list(self.existing.get("embeds_json") or [])
        if len(embeds_list) >= 10:
            return await interaction.followup.send("❌ Discord allows up to 10 embeds per message.", ephemeral=True)
        embeds_list.append({
            "title": self.emb_title.value.strip(),
            "description": self.emb_desc.value.strip(),
            "color": parse_hex_color(self.emb_color.value, 0x9B59B6),
            "image": self.emb_image.value.strip(),
            "footer": "",
            "thumbnail": "",
            "fields": [],
        })
        await db.upsert_saved_embed(
            interaction.guild.id,
            self.preset_name,
            embeds_list,
            self.existing.get("buttons_json") or [],
            outside_text=self.existing.get("outside_text", ""),
        )
        saved = await db.get_saved_embed(interaction.guild.id, self.preset_name)
        await ServerBuilderCog.refresh_posted_embed_if_any(interaction.guild, saved)
        await interaction.followup.send(
            f"✅ Stacked embed card **#{len(embeds_list)}** onto preset **`{self.preset_name}`**!",
            ephemeral=True,
        )


class InfoHubDynamicButton(discord.ui.Button):
    def __init__(self, guild_id: int, hub_preset: str, idx: int, btn_cfg: dict):
        label = (btn_cfg.get("label") or f"Section {idx + 1}")[:80]
        style = parse_button_style(btn_cfg.get("style", "red"))
        emoji = (btn_cfg.get("emoji") or "").strip() or None
        custom_id = f"infohub:{guild_id}:{hub_preset}:{idx}"
        super().__init__(label=label, style=style, emoji=emoji, custom_id=custom_id)
        self.guild_id = guild_id
        self.hub_preset = hub_preset
        self.idx = idx

    async def callback(self, interaction: discord.Interaction):
        hub = await db.get_saved_embed(self.guild_id, self.hub_preset)
        if not hub:
            return await interaction.response.send_message("❌ This guide section is no longer configured.", ephemeral=True)
        buttons = hub.get("buttons_json") or []
        if self.idx >= len(buttons):
            return await interaction.response.send_message("❌ Button configuration not found.", ephemeral=True)

        target_presets = buttons[self.idx].get("target_presets") or []
        embeds_to_show = []
        for pname in target_presets:
            target_doc = await db.get_saved_embed(self.guild_id, pname)
            if target_doc:
                for ed in target_doc.get("embeds_json") or []:
                    embeds_to_show.append(build_embed_from_dict(ed))

        if not embeds_to_show:
            return await interaction.response.send_message("ℹ️ No content has been linked to this button yet.", ephemeral=True)
        await interaction.response.send_message(embeds=embeds_to_show[:10], ephemeral=True)


class InfoHubDynamicView(discord.ui.View):
    def __init__(self, guild_id: int, hub_preset: str, buttons_list: list[dict]):
        super().__init__(timeout=None)
        for idx, btn_cfg in enumerate(buttons_list[:25]):
            self.add_item(InfoHubDynamicButton(guild_id, hub_preset, idx, btn_cfg))


class ServerBuilderCog(commands.Cog, name="Announcements & Embed Studio"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def register_persistent_info_hubs(self):
        for guild in self.bot.guilds:
            presets = await db.list_saved_embeds(guild.id)
            for p in presets:
                btns = p.get("buttons_json") or []
                if btns:
                    self.bot.add_view(InfoHubDynamicView(guild.id, p["preset_name"], btns))

    @staticmethod
    async def refresh_posted_embed_if_any(guild: discord.Guild, saved: Optional[dict]):
        if not saved:
            return
        ch_id = saved.get("posted_channel_id")
        msg_id = saved.get("posted_message_id")
        if not ch_id or not msg_id:
            return
        channel = guild.get_channel(int(ch_id))
        if not isinstance(channel, discord.TextChannel):
            return
        try:
            msg = await channel.fetch_message(int(msg_id))
            embeds = [build_embed_from_dict(e) for e in (saved.get("embeds_json") or [])][:10]
            btns = saved.get("buttons_json") or []
            view = InfoHubDynamicView(guild.id, saved["preset_name"], btns) if btns else None
            await msg.edit(content=saved.get("outside_text") or None, embeds=embeds, view=view)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass

    @app_commands.command(name="announce", description="Staff/Admin: Write a rich announcement in a form & ping outside the embed")
    @app_commands.guild_only()
    @app_commands.choices(
        ping_everyone=[
            app_commands.Choice(name="No @everyone/@here", value="none"),
            app_commands.Choice(name="@everyone", value="@everyone"),
            app_commands.Choice(name="@here", value="@here"),
        ]
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def announce_cmd(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        ping_role: Optional[discord.Role] = None,
        ping_everyone: str = "none",
    ):
        pings = []
        if ping_everyone in {"@everyone", "@here"}:
            pings.append(ping_everyone)
        if ping_role:
            pings.append(ping_role.mention)
        await interaction.response.send_modal(AnnouncementModal(channel, " ".join(pings)))

    @app_commands.command(name="embed", description="Mimu/Discohook-style Embed Studio & Interactive Ephemeral Info-Hub Builder")
    @app_commands.guild_only()
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Create / Edit Embed Preset", value="create"),
            app_commands.Choice(name="Add Stacked Embed Card to Preset", value="add_stack"),
            app_commands.Choice(name="Add / Update Info-Hub Button on Preset", value="add_button"),
            app_commands.Choice(name="Clear Info-Hub Buttons on Preset", value="clear_buttons"),
            app_commands.Choice(name="Post Preset to Channel", value="post"),
            app_commands.Choice(name="List Saved Presets", value="list"),
            app_commands.Choice(name="Delete Preset", value="delete"),
        ],
        button_color=[
            app_commands.Choice(name="Red", value="red"),
            app_commands.Choice(name="Blue (Blurple)", value="blue"),
            app_commands.Choice(name="Green", value="green"),
            app_commands.Choice(name="Grey", value="grey"),
        ],
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def embed_cmd(
        self,
        interaction: discord.Interaction,
        action: str,
        preset: Optional[str] = None,
        channel: Optional[discord.TextChannel] = None,
        outside_text: Optional[str] = None,
        button_label: Optional[str] = None,
        button_targets: Optional[str] = None,
        button_color: str = "red",
        button_emoji: Optional[str] = None,
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        gid = interaction.guild.id
        if action == "list":
            all_presets = await db.list_saved_embeds(gid)
            if not all_presets:
                return await interaction.response.send_message(
                    "📭 No saved embed presets yet. Run `/embed action:Create preset:guide-main` to start!", ephemeral=True
                )
            lines = [
                f"• **`{p['preset_name']}`** — `{len(p.get('embeds_json') or [])}` embed(s), `{len(p.get('buttons_json') or [])}` button(s)"
                for p in all_presets
            ]
            return await interaction.response.send_message(
                embed=discord.Embed(title="🎨 Saved Embed & Info-Hub Presets", description="\n".join(lines), color=0x5865F2),
                ephemeral=True,
            )

        if not preset:
            return await interaction.response.send_message("❌ Specify a `preset` name.", ephemeral=True)
        pname = preset.strip().lower()
        existing = await db.get_saved_embed(gid, pname)

        if action == "create":
            return await interaction.response.send_modal(EmbedPresetModal(pname, existing, outside_text or ""))

        if not existing:
            return await interaction.response.send_message(
                f"❌ Preset **`{pname}`** does not exist yet. Create it with `/embed action:Create preset:{pname}`.", ephemeral=True
            )

        if action == "add_stack":
            return await interaction.response.send_modal(EmbedStackExtraModal(pname, existing))

        if action == "add_button":
            if not button_label or not button_targets:
                return await interaction.response.send_message("❌ Provide both `button_label` and `button_targets`.", ephemeral=True)
            targets = [t.strip().lower() for t in button_targets.split(",") if t.strip()]
            buttons_list = list(existing.get("buttons_json") or [])
            updated_btn = {
                "label": button_label.strip()[:80],
                "target_presets": targets,
                "style": button_color,
                "emoji": (button_emoji or "").strip(),
            }
            replaced = False
            for i, b in enumerate(buttons_list):
                if b.get("label", "").lower() == updated_btn["label"].lower():
                    buttons_list[i] = updated_btn
                    replaced = True
                    break
            if not replaced:
                if len(buttons_list) >= 25:
                    return await interaction.response.send_message("❌ Maximum 25 buttons per message.", ephemeral=True)
                buttons_list.append(updated_btn)

            await db.upsert_saved_embed(gid, pname, existing.get("embeds_json") or [], buttons_list, outside_text=existing.get("outside_text", ""))
            saved = await db.get_saved_embed(gid, pname)
            self.bot.add_view(InfoHubDynamicView(gid, pname, buttons_list))
            await self.refresh_posted_embed_if_any(interaction.guild, saved)
            return await interaction.response.send_message(
                f"✅ {'Updated' if replaced else 'Added'} button **{updated_btn['label']}** → opens `{', '.join(targets)}` privately!",
                ephemeral=True,
            )

        if action == "clear_buttons":
            await db.upsert_saved_embed(gid, pname, existing.get("embeds_json") or [], [], outside_text=existing.get("outside_text", ""))
            saved = await db.get_saved_embed(gid, pname)
            await self.refresh_posted_embed_if_any(interaction.guild, saved)
            return await interaction.response.send_message(f"🧹 Cleared buttons on **`{pname}`**.", ephemeral=True)

        if action == "delete":
            await db.delete_saved_embed(gid, pname)
            return await interaction.response.send_message(f"🗑️ Deleted preset **`{pname}`**.", ephemeral=True)

        if action == "post":
            target_ch = channel or interaction.channel
            if not isinstance(target_ch, discord.TextChannel):
                return await interaction.response.send_message("❌ Select a text channel.", ephemeral=True)
            embeds_to_send = [build_embed_from_dict(e) for e in (existing.get("embeds_json") or [])][:10]
            btns = existing.get("buttons_json") or []
            view = InfoHubDynamicView(gid, pname, btns) if btns else None
            if view:
                self.bot.add_view(view)
            out_txt = outside_text if outside_text is not None else (existing.get("outside_text") or "")
            sent = await target_ch.send(content=out_txt or None, embeds=embeds_to_send, view=view)
            await db.upsert_saved_embed(
                gid, pname, existing.get("embeds_json") or [], btns,
                outside_text=out_txt, posted_channel_id=target_ch.id, posted_message_id=sent.id,
            )
            await interaction.response.send_message(f"🚀 Posted **`{pname}`** in {target_ch.mention}!", ephemeral=True)


# ==============================================================================
# SECTION 13: REACTION ROLES & MANUAL FOCUS MODE COG
# ==============================================================================

class RolePanelButton(discord.ui.Button):
    def __init__(self, guild_id: int, panel_name: str, role_id: int, label: str, style: discord.ButtonStyle, emoji: Optional[str]):
        super().__init__(
            label=label[:80],
            style=style,
            emoji=emoji or None,
            custom_id=f"rpanel:{guild_id}:{panel_name}:{role_id}",
        )
        self.guild_id = guild_id
        self.panel_name = panel_name
        self.role_id = role_id

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild:
            return
        member = interaction.user if isinstance(interaction.user, discord.Member) else guild.get_member(interaction.user.id)
        role = guild.get_role(self.role_id)
        if not member or not role:
            return await interaction.response.send_message("❌ That role no longer exists.", ephemeral=True)
        me = guild.me
        if not me or not me.guild_permissions.manage_roles or role.managed or me.top_role <= role:
            return await interaction.response.send_message(f"❌ Missing permissions to assign {role.mention}.", ephemeral=True)

        panel = await db.get_role_panel(guild.id, self.panel_name)
        single_choice = bool(panel.get("single_choice")) if panel else False
        try:
            if role in member.roles:
                await member.remove_roles(role, reason="Self-assign role panel toggle")
                return await interaction.response.send_message(f"➖ Removed {role.mention}.", ephemeral=True)
            if single_choice and panel:
                other_ids = {int(it["role_id"]) for it in (panel.get("items_json") or []) if int(it["role_id"]) != role.id}
                to_remove = [r for r in member.roles if r.id in other_ids and not r.managed and me.top_role > r]
                if to_remove:
                    await member.remove_roles(*to_remove, reason="Single-choice role panel switch")
            await member.add_roles(role, reason="Self-assign role panel toggle")
            await interaction.response.send_message(f"✅ Added {role.mention}!", ephemeral=True)
        except discord.HTTPException as exc:
            await interaction.response.send_message(f"❌ Failed to update role: `{exc}`", ephemeral=True)


class RolePanelView(discord.ui.View):
    def __init__(self, guild_id: int, panel_name: str, items: list[dict]):
        super().__init__(timeout=None)
        for it in items[:25]:
            self.add_item(
                RolePanelButton(
                    guild_id=guild_id,
                    panel_name=panel_name,
                    role_id=int(it["role_id"]),
                    label=it.get("label") or "Role",
                    style=parse_button_style(it.get("style", "blue")),
                    emoji=(it.get("emoji") or "").strip() or None,
                )
            )


class RolePanelQuickPostView(discord.ui.View):
    """Ephemeral helper attached to /rolepanel previews so admins can post or edit immediately."""

    def __init__(self, bot: commands.Bot, guild_id: int, panel_name: str, default_channel_id: Optional[int] = None):
        super().__init__(timeout=180)
        self.bot = bot
        self.guild_id = guild_id
        self.panel_name = panel_name
        self.selected_channel_id = default_channel_id

    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=[discord.ChannelType.text],
        placeholder="Pick a channel to post this role panel...",
        min_values=1,
        max_values=1,
        row=0,
    )
    async def channel_select(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        self.selected_channel_id = select.values[0].id
        await interaction.response.defer()

    @discord.ui.button(label="🚀 Post Panel Now", style=discord.ButtonStyle.success, row=1)
    async def post_now_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.guild:
            return
        panel = await db.get_role_panel(self.guild_id, self.panel_name)
        if not panel:
            return await interaction.response.send_message(f"❌ Panel **`{self.panel_name}`** not found.", ephemeral=True)
        items = panel.get("items_json") or []
        if not items:
            return await interaction.response.send_message(
                "❌ Add at least one role button first (`action: Add Role Button to Panel`)!",
                ephemeral=True,
            )

        target_ch = (
            interaction.guild.get_channel(self.selected_channel_id)
            if self.selected_channel_id
            else interaction.channel
        )
        if not isinstance(target_ch, discord.TextChannel):
            return await interaction.response.send_message("❌ Please select a valid text channel above.", ephemeral=True)

        embed, view = RoleAndFocusCog.build_role_panel_message(self.guild_id, panel)
        if view:
            self.bot.add_view(view)
        try:
            sent = await target_ch.send(embed=embed, view=view)
        except discord.HTTPException as exc:
            return await interaction.response.send_message(f"❌ Failed to post panel: `{exc}`", ephemeral=True)

        await db.upsert_role_panel(
            self.guild_id,
            self.panel_name,
            panel["title"],
            panel["description"],
            panel["color"],
            panel["single_choice"],
            items,
            channel_id=target_ch.id,
            message_id=sent.id,
        )
        await interaction.response.send_message(
            f"🚀 Posted role panel **`{self.panel_name}`** in {target_ch.mention}!",
            ephemeral=True,
        )


class FocusRoleButton(discord.ui.Button):
    def __init__(self, role_id: int, label: str, emoji: Optional[str], active: bool):
        super().__init__(
            label=f"{'✅ ' if active else ''}{label}"[:80],
            style=discord.ButtonStyle.success if active else discord.ButtonStyle.primary,
            emoji=emoji or None,
        )
        self.role_id = role_id

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild:
            return
        member = interaction.user if isinstance(interaction.user, discord.Member) else guild.get_member(interaction.user.id)
        role = guild.get_role(self.role_id)
        if not member or not role:
            return await interaction.response.send_message("❌ Configured focus role not found.", ephemeral=True)
        me = guild.me
        if not me or not me.guild_permissions.manage_roles or role.managed or me.top_role <= role:
            return await interaction.response.send_message(f"❌ Missing permissions to toggle {role.mention}.", ephemeral=True)

        if role in member.roles:
            await member.remove_roles(role, reason="Focus Mode toggled off")
            status_msg = f"🔓 Removed {role.mention} — distraction chats restored!"
        else:
            await member.add_roles(role, reason="Focus Mode toggled on")
            status_msg = f"🔒 Enabled {role.mention} — distraction channels hidden while you study!"

        settings = await db.get_guild_settings(guild.id)
        focus_roles = settings.get("focus_roles_json") or []
        embed = RoleAndFocusCog.build_focus_embed(guild, member, focus_roles)
        view = FocusModeView(guild, member, focus_roles)
        await interaction.response.edit_message(content=status_msg, embed=embed, view=view)


class FocusModeView(discord.ui.View):
    def __init__(self, guild: discord.Guild, member: discord.Member, focus_roles: list[dict]):
        super().__init__(timeout=180)
        member_role_ids = {r.id for r in member.roles}
        for fr in focus_roles[:20]:
            rid = int(fr["role_id"])
            role = guild.get_role(rid)
            lbl = fr.get("label") or (f"@{role.name}" if role else f"Role {rid}")
            self.add_item(
                FocusRoleButton(
                    role_id=rid,
                    label=lbl,
                    emoji=(fr.get("emoji") or "").strip() or None,
                    active=rid in member_role_ids,
                )
            )


class RoleAndFocusCog(commands.Cog, name="Reaction Roles & Focus Mode"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def register_persistent_role_panels(self):
        for guild in self.bot.guilds:
            panels = await db.list_role_panels(guild.id)
            for p in panels:
                items = p.get("items_json") or []
                if items:
                    self.bot.add_view(RolePanelView(guild.id, p["panel_name"], items))

    @staticmethod
    def build_focus_embed(guild: discord.Guild, member: discord.Member, focus_roles: list[dict]) -> discord.Embed:
        lines = []
        for fr in focus_roles:
            rid = int(fr["role_id"])
            role = guild.get_role(rid)
            mention = role.mention if role else f"`Deleted Role ({rid})`"
            desc = fr.get("description") or "Hides distracting channels while you study"
            active_badge = " **(Active)**" if any(r.id == rid for r in member.roles) else ""
            lines.append(f"• {mention}{active_badge} — {desc}")

        return discord.Embed(
            title="Hey! If too many chats are distracting you...",
            description=(
                "Toggle a Focus Mode role below to hide distracting server chats while you study:\n\n"
                + ("\n".join(lines) if lines else "*No focus roles configured yet.*")
                + "\n\nClick a button below to toggle that role on or off!"
            ),
            color=0x57F287,
        )

    @app_commands.command(name="rolepanel", description="Admin: Build & post self-assign reaction role button panels")
    @app_commands.guild_only()
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Create / Update Panel Info", value="create"),
            app_commands.Choice(name="Add Role Button to Panel", value="add_role"),
            app_commands.Choice(name="Remove Role Button from Panel", value="remove_role"),
            app_commands.Choice(name="Post Panel to Channel", value="post"),
            app_commands.Choice(name="List Panels", value="list"),
        ],
        button_color=[
            app_commands.Choice(name="Blue", value="blue"),
            app_commands.Choice(name="Green", value="green"),
            app_commands.Choice(name="Red", value="red"),
            app_commands.Choice(name="Grey", value="grey"),
        ],
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def rolepanel_cmd(
        self,
        interaction: discord.Interaction,
        action: str,
        panel_name: Optional[str] = None,
        title: Optional[str] = None,
        description: Optional[str] = None,
        role: Optional[discord.Role] = None,
        label: Optional[str] = None,
        emoji: Optional[str] = None,
        button_color: str = "blue",
        single_choice: bool = False,
        channel: Optional[discord.TextChannel] = None,
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        gid = interaction.guild.id
        if action == "list":
            panels = await db.list_role_panels(gid)
            if not panels:
                return await interaction.response.send_message("📭 No role panels created yet.", ephemeral=True)
            lines = [f"• **`{p['panel_name']}`** — *{p['title']}* (`{len(p.get('items_json') or [])}` roles)" for p in panels]
            return await interaction.response.send_message(
                embed=discord.Embed(title="🎭 Server Role Panels", description="\n".join(lines), color=0x5865F2), ephemeral=True
            )

        if not panel_name:
            return await interaction.response.send_message("❌ Specify a `panel_name`.", ephemeral=True)
        pname = panel_name.strip().lower()
        existing = await db.get_role_panel(gid, pname)

        if action == "create":
            t = title or (existing["title"] if existing else f"🎭 {pname.replace('-', ' ').title()}")
            d = description if description is not None else (existing["description"] if existing else "Click a button below to toggle your roles!")
            items = existing.get("items_json") or [] if existing else []
            await db.upsert_role_panel(gid, pname, t, d, 0x5865F2, single_choice, items)
            saved = await db.get_role_panel(gid, pname)
            await self.refresh_posted_role_panel_if_any(interaction.guild, saved)
            preview_embed, _ = self.build_role_panel_message(gid, saved)
            quick_view = RolePanelQuickPostView(
                self.bot, gid, pname, channel.id if isinstance(channel, discord.TextChannel) else None
            )
            return await interaction.response.send_message(
                content=f"✅ Saved role panel **`{pname}`**! Add role buttons next, or post anytime below:",
                embed=preview_embed,
                view=quick_view,
                ephemeral=True,
            )

        if not existing:
            return await interaction.response.send_message(f"❌ Panel **`{pname}`** does not exist yet.", ephemeral=True)

        if action == "add_role":
            if not role:
                return await interaction.response.send_message("❌ Select a `role`.", ephemeral=True)
            items = [it for it in (existing.get("items_json") or []) if int(it["role_id"]) != role.id]
            items.append({"role_id": role.id, "label": (label or role.name)[:80], "emoji": (emoji or "").strip(), "style": button_color})
            await db.upsert_role_panel(gid, pname, existing["title"], existing["description"], existing["color"], existing["single_choice"], items)
            saved = await db.get_role_panel(gid, pname)
            self.bot.add_view(RolePanelView(gid, pname, items))
            await self.refresh_posted_role_panel_if_any(interaction.guild, saved)
            preview_embed, _ = self.build_role_panel_message(gid, saved)

            posted_note = ""
            if isinstance(channel, discord.TextChannel):
                pub_embed, pub_view = self.build_role_panel_message(gid, saved)
                if pub_view:
                    self.bot.add_view(pub_view)
                sent = await channel.send(embed=pub_embed, view=pub_view)
                await db.upsert_role_panel(
                    gid, pname, saved["title"], saved["description"], saved["color"], saved["single_choice"], items,
                    channel_id=channel.id, message_id=sent.id,
                )
                posted_note = f"\n🚀 Also posted live panel to {channel.mention}!"

            quick_view = RolePanelQuickPostView(
                self.bot, gid, pname, channel.id if isinstance(channel, discord.TextChannel) else saved.get("channel_id")
            )
            return await interaction.response.send_message(
                content=f"✅ Added {role.mention} to panel **`{pname}`**!{posted_note}",
                embed=preview_embed,
                view=quick_view,
                ephemeral=True,
            )

        if action == "remove_role":
            if not role:
                return await interaction.response.send_message("❌ Select a `role`.", ephemeral=True)
            items = [it for it in (existing.get("items_json") or []) if int(it["role_id"]) != role.id]
            await db.upsert_role_panel(gid, pname, existing["title"], existing["description"], existing["color"], existing["single_choice"], items)
            saved = await db.get_role_panel(gid, pname)
            await self.refresh_posted_role_panel_if_any(interaction.guild, saved)
            preview_embed, _ = self.build_role_panel_message(gid, saved)
            quick_view = RolePanelQuickPostView(self.bot, gid, pname, saved.get("channel_id"))
            return await interaction.response.send_message(
                content=f"🗑️ Removed {role.mention} from panel **`{pname}`** (any posted panel auto-refreshed).",
                embed=preview_embed,
                view=quick_view,
                ephemeral=True,
            )

        if action == "post":
            items = existing.get("items_json") or []
            if not items:
                return await interaction.response.send_message("❌ Add at least one role button first!", ephemeral=True)
            target_ch = channel or interaction.channel
            if not isinstance(target_ch, discord.TextChannel):
                return await interaction.response.send_message("❌ Select a text channel.", ephemeral=True)
            embed, view = self.build_role_panel_message(gid, existing)
            if view:
                self.bot.add_view(view)
            sent = await target_ch.send(embed=embed, view=view)
            await db.upsert_role_panel(
                gid, pname, existing["title"], existing["description"], existing["color"], existing["single_choice"], items,
                channel_id=target_ch.id, message_id=sent.id,
            )
            await interaction.response.send_message(f"🚀 Posted role panel **`{pname}`** in {target_ch.mention}!", ephemeral=True)

    @staticmethod
    def build_role_panel_message(guild_id: int, panel: dict) -> tuple[discord.Embed, Optional[RolePanelView]]:
        items = panel.get("items_json") or []
        role_lines = [f"{(it['emoji'] + ' ') if it.get('emoji') else ''}**{it['label']}** → <@&{it['role_id']}>" for it in items]
        mode_note = "Pick **one** role below" if panel.get("single_choice") else "Toggle **one or more** roles below"
        desc = f"{panel['description']}\n\n" + ("\n".join(role_lines) if role_lines else "*No role buttons added yet.*")
        embed = discord.Embed(
            title=panel["title"],
            description=desc,
            color=int(panel.get("color", 0x5865F2)),
        )
        embed.set_footer(text=mode_note)
        view = RolePanelView(guild_id, panel["panel_name"], items) if items else None
        return embed, view

    @classmethod
    async def refresh_posted_role_panel_if_any(cls, guild: discord.Guild, panel: Optional[dict]):
        if not panel:
            return
        ch_id = panel.get("channel_id")
        msg_id = panel.get("message_id")
        if not ch_id or not msg_id:
            return
        channel = guild.get_channel(int(ch_id))
        if not isinstance(channel, discord.TextChannel):
            return
        try:
            msg = await channel.fetch_message(int(msg_id))
            embed, view = cls.build_role_panel_message(guild.id, panel)
            await msg.edit(embed=embed, view=view)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass

    @app_commands.command(name="focus-setup", description="Admin: Manually configure Focus Mode distraction-blocker roles")
    @app_commands.guild_only()
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Add / Update Focus Role", value="add"),
            app_commands.Choice(name="Remove Focus Role", value="remove"),
            app_commands.Choice(name="List Configured Focus Roles", value="list"),
            app_commands.Choice(name="Clear All Focus Roles", value="clear"),
        ]
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def focus_setup_cmd(
        self,
        interaction: discord.Interaction,
        action: str,
        role: Optional[discord.Role] = None,
        label: Optional[str] = None,
        description: Optional[str] = None,
        emoji: Optional[str] = None,
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        gid = interaction.guild.id
        settings = await db.get_guild_settings(gid)
        focus_roles = list(settings.get("focus_roles_json") or [])

        if action == "list":
            if not focus_roles:
                return await interaction.response.send_message("📭 No focus roles configured yet.", ephemeral=True)
            lines = [f"• <@&{fr['role_id']}> (**{fr.get('label', 'Focus')}**) — {fr.get('description', '')}" for fr in focus_roles]
            return await interaction.response.send_message(
                embed=discord.Embed(title="🧘 Manually Configured Focus Roles", description="\n".join(lines), color=0x57F287), ephemeral=True
            )

        if action == "clear":
            await db.update_guild_setting(gid, "focus_roles_json", [])
            return await interaction.response.send_message("🧹 Cleared all configured focus roles.", ephemeral=True)

        if not role:
            return await interaction.response.send_message("❌ Specify a `role`.", ephemeral=True)

        if action == "remove":
            await db.update_guild_setting(gid, "focus_roles_json", [fr for fr in focus_roles if int(fr["role_id"]) != role.id])
            return await interaction.response.send_message(f"🗑️ Removed {role.mention} from Focus Mode.", ephemeral=True)

        focus_roles = [fr for fr in focus_roles if int(fr["role_id"]) != role.id]
        focus_roles.append({
            "role_id": role.id,
            "label": (label or f"@{role.name}")[:80],
            "description": (description or "Hides distracting chats so you can stay locked in")[:150],
            "emoji": (emoji or "").strip(),
        })
        await db.update_guild_setting(gid, "focus_roles_json", focus_roles)
        await interaction.response.send_message(f"✅ Added {role.mention} to `/focus`!", ephemeral=True)

    @app_commands.command(name="focus", description="Toggle distraction-hiding Focus Mode roles configured by server admins")
    @app_commands.guild_only()
    async def focus_cmd(self, interaction: discord.Interaction):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        settings = await db.get_guild_settings(interaction.guild.id)
        focus_roles = settings.get("focus_roles_json") or []
        if not focus_roles:
            return await interaction.response.send_message("ℹ️ No Focus Mode roles configured yet.", ephemeral=True)
        member = interaction.user if isinstance(interaction.user, discord.Member) else interaction.guild.get_member(interaction.user.id)
        if not member:
            return await interaction.response.send_message("❌ Could not resolve server member.", ephemeral=True)
        embed = self.build_focus_embed(interaction.guild, member, focus_roles)
        view = FocusModeView(interaction.guild, member, focus_roles)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)


# ==============================================================================
# SECTION 14: DM-TO-FORUM MODMAIL HELP DESK COG
# ==============================================================================

class ModMailCloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Close & Archive Ticket", style=discord.ButtonStyle.danger, emoji="🔒", custom_id="modmail_close_ticket")
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.guild or not isinstance(interaction.channel, discord.Thread):
            return await interaction.response.send_message("❌ Use this inside a ModMail forum thread.", ephemeral=True)
        ticket = await db.get_ticket_by_thread(interaction.channel.id)
        if not ticket:
            return await interaction.response.send_message("❌ No ModMail ticket linked to this thread.", ephemeral=True)

        await interaction.response.defer(ephemeral=True)
        await db.close_modmail_ticket(ticket["guild_id"], ticket["user_id"])
        user = interaction.client.get_user(ticket["user_id"])
        if user is None:
            try:
                user = await interaction.client.fetch_user(ticket["user_id"])
            except discord.HTTPException:
                user = None
        if user:
            try:
                await user.send(
                    f"🔒 Your support ticket with **{interaction.guild.name}** has been closed by staff. "
                    "Send a new DM anytime if you need help again!"
                )
            except discord.HTTPException:
                pass

        await interaction.followup.send("🔒 Ticket closed and thread archived!", ephemeral=True)
        try:
            await interaction.channel.send(f"🔒 Ticket closed by {interaction.user.mention}.")
            await interaction.channel.edit(archived=True, locked=True)
        except discord.HTTPException:
            pass


class ModMailCog(commands.Cog, name="ModMail Help Desk"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _find_target_guild_for_dm(self, user: discord.User) -> Optional[tuple[discord.Guild, dict]]:
        for guild in self.bot.guilds:
            if guild.get_member(user.id):
                settings = await db.get_guild_settings(guild.id)
                if settings.get("modmail_forum_id"):
                    return guild, settings
        return None

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return

        if message.guild is None:
            existing_ticket = await db.get_open_ticket_by_user(message.author.id)
            guild = self.bot.get_guild(existing_ticket["guild_id"]) if existing_ticket else None
            settings = await db.get_guild_settings(guild.id) if guild else None

            if not guild or not settings or not settings.get("modmail_forum_id"):
                found = await self._find_target_guild_for_dm(message.author)
                if not found:
                    return
                guild, settings = found
                existing_ticket = None

            forum = guild.get_channel(int(settings["modmail_forum_id"]))
            if not isinstance(forum, discord.ForumChannel):
                return

            thread = guild.get_thread(int(existing_ticket["thread_id"])) if existing_ticket else None
            if thread is None and existing_ticket:
                try:
                    fetched = await guild.fetch_channel(int(existing_ticket["thread_id"]))
                    if isinstance(fetched, discord.Thread):
                        thread = fetched
                except discord.HTTPException:
                    thread = None

            if thread is None or thread.archived:
                member = guild.get_member(message.author.id)
                stats = await db.get_user_vc_stats(guild.id, message.author.id)
                staff_ping = f"<@&{settings['modmail_staff_role_id']}> " if settings.get("modmail_staff_role_id") else ""
                intro_embed = discord.Embed(
                    title=f"📬 ModMail Ticket — {message.author} (`{message.author.id}`)",
                    description=(
                        f"**Member:** {message.author.mention}\n"
                        f"**Joined Server:** {discord.utils.format_dt(member.joined_at, 'R') if member and member.joined_at else 'Unknown'}\n"
                        f"**Total Study Time:** `{format_seconds(stats.get('total_seconds', 0))}`\n\n"
                        "• Type any message here to reply directly to the member's DMs.\n"
                        "• Start a message with `//` for an **internal staff-only note**."
                    ),
                    color=0x5865F2,
                )
                intro_embed.set_thumbnail(url=message.author.display_avatar.url)
                created = await forum.create_thread(
                    name=f"🎫 {message.author.name} ({message.author.id})",
                    content=f"{staff_ping}New support ticket opened by {message.author.mention}!",
                    embed=intro_embed,
                    view=ModMailCloseView(),
                )
                thread = created.thread if hasattr(created, "thread") else created
                await db.upsert_modmail_ticket(guild.id, message.author.id, thread.id, "open")
                try:
                    await message.author.send(
                        f"📨 **Support Ticket Opened in {guild.name}!**\n"
                        "Our staff team has received your message and will reply right here in your DMs."
                    )
                except discord.HTTPException:
                    pass

            relay_embed = discord.Embed(
                description=message.content or "*[Attachment only]*",
                color=0x3498DB,
                timestamp=datetime.datetime.now(UTC),
            )
            relay_embed.set_author(name=f"{message.author.display_name} (Member)", icon_url=message.author.display_avatar.url)
            if message.attachments:
                relay_embed.add_field(name="📎 Attachments", value="\n".join(a.url for a in message.attachments), inline=False)
            await thread.send(embed=relay_embed)
            try:
                await message.add_reaction("✅")
            except discord.HTTPException:
                pass
            return

        if isinstance(message.channel, discord.Thread):
            if message.content.startswith("//"):
                return
            ticket = await db.get_ticket_by_thread(message.channel.id)
            if not ticket or ticket.get("status") != "open":
                return
            target_user = self.bot.get_user(ticket["user_id"])
            if target_user is None:
                try:
                    target_user = await self.bot.fetch_user(ticket["user_id"])
                except discord.HTTPException:
                    return

            guild_obj = self.bot.get_guild(int(ticket["guild_id"])) or message.guild
            staff_embed = discord.Embed(
                description=message.content or "*[Attachment only]*",
                color=0x57F287,
                timestamp=datetime.datetime.now(UTC),
            )
            staff_embed.set_author(
                name=f"{message.author.display_name} • {guild_obj.name} Staff",
                icon_url=message.author.display_avatar.url,
            )
            if message.attachments:
                staff_embed.add_field(name="📎 Attachments", value="\n".join(a.url for a in message.attachments), inline=False)
            try:
                await target_user.send(embed=staff_embed)
                await message.add_reaction("📨")
            except discord.HTTPException:
                await message.channel.send("⚠️ Could not deliver DM to the user.")

    @app_commands.command(name="modmail-setup", description="Admin: Configure the private Staff Forum for DM ModMail tickets")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_guild=True)
    async def modmail_setup_cmd(
        self,
        interaction: discord.Interaction,
        forum_channel: discord.ForumChannel,
        staff_role: Optional[discord.Role] = None,
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        await db.update_guild_setting(interaction.guild.id, "modmail_forum_id", forum_channel.id)
        await db.update_guild_setting(interaction.guild.id, "modmail_staff_role_id", staff_role.id if staff_role else None)
        await interaction.response.send_message(
            f"✅ **ModMail Help Desk Enabled!** Forum: {forum_channel.mention}", ephemeral=True
        )


# ==============================================================================
# SECTION 15: CUSTOM WEEKLY & MONTHLY RECAPS, BONUS RULES, PROFILE, QUESTS & SOCIAL
# ==============================================================================

QUEST_DEFINITIONS = {
    "daily": [
        {"id": "d_study_60", "title": "Study for 60 minutes in tracked VCs today", "target": 3600, "reward": 75, "metric": "daily_vc"},
        {"id": "d_cam_30", "title": "Study 30 minutes with Cam or SS on today", "target": 1800, "reward": 90, "metric": "daily_cam_ss"},
        {"id": "d_diary", "title": "Log a Focus Diary reflection today", "target": 1, "reward": 50, "metric": "daily_diary"},
    ],
    "weekly": [
        {"id": "w_study_10h", "title": "Accumulate 10 hours of tracked VC study this week", "target": 36000, "reward": 400, "metric": "weekly_vc"},
        {"id": "w_tasks_5", "title": "Complete 5 tasks on your study task board", "target": 5, "reward": 200, "metric": "completed_tasks"},
    ],
}


class QuestsClaimView(discord.ui.View):
    def __init__(self, guild_id: int, user_id: int, claimable_ids: list[str]):
        super().__init__(timeout=120)
        self.guild_id = guild_id
        self.user_id = user_id
        self.claimable_ids = claimable_ids
        self.claim_all_btn.disabled = len(claimable_ids) == 0

    @discord.ui.button(label="Claim Completed Quests", style=discord.ButtonStyle.success, emoji="🎁")
    async def claim_all_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.guild:
            return
        if interaction.user.id != self.user_id:
            return await interaction.response.send_message("ℹ️ Run `/quests` to claim your own rewards!", ephemeral=True)
        cog: Optional[CommunityExtrasCog] = interaction.client.get_cog("Recaps, Profile & Quests")
        if not cog:
            return
        total_reward, count = await cog.claim_ready_quests(interaction.guild, interaction.user)
        embed, new_claimable = await cog.build_quests_embed(interaction.guild, interaction.user)
        self.claimable_ids = new_claimable
        self.claim_all_btn.disabled = True
        msg = f"🎉 Claimed **{count}** quest(s) for **+{total_reward:,}** coins!" if count > 0 else "ℹ️ No new quests ready to claim."
        await interaction.response.edit_message(content=msg, embed=embed, view=self)


class CommunityExtrasCog(commands.Cog, name="Recaps, Profile & Quests"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.afk_users: dict[tuple[int, int], dict] = {}

    async def cog_load(self):
        self.scheduled_recap_loop.start()

    async def cog_unload(self):
        self.scheduled_recap_loop.cancel()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or not message.guild:
            return
        gid = message.guild.id
        uid = message.author.id

        sender_afk = self.afk_users.pop((gid, uid), None)
        if sender_afk:
            elapsed = max(0, int((datetime.datetime.now(UTC) - sender_afk["since_utc"]).total_seconds()))
            try:
                await message.reply(
                    f"👋 Welcome back {message.author.mention}! Your AFK status has been cleared (`{format_seconds(elapsed)}` away).",
                    delete_after=10,
                    mention_author=False,
                )
            except discord.HTTPException:
                pass

        pinged_ids = {m.id for m in message.mentions if not m.bot}
        if message.reference and message.reference.resolved and isinstance(message.reference.resolved, discord.Message):
            ref_author = message.reference.resolved.author
            if not ref_author.bot:
                pinged_ids.add(ref_author.id)

        for pid in pinged_ids:
            afk_info = self.afk_users.get((gid, pid))
            if afk_info:
                ts_unix = int(afk_info["since_utc"].timestamp())
                try:
                    await message.reply(
                        f"💤 <@{pid}> is currently AFK since <t:{ts_unix}:R>: **{afk_info['reason']}**",
                        mention_author=False,
                    )
                except discord.HTTPException:
                    pass

    @app_commands.command(name="afk", description="Set your AFK status with a custom note (auto-clears when you chat)")
    @app_commands.guild_only()
    async def afk_cmd(self, interaction: discord.Interaction, reason: str = "Focusing / Away"):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        clean_reason = reason.strip()[:200] or "Focusing / Away"
        self.afk_users[(interaction.guild.id, interaction.user.id)] = {
            "reason": clean_reason,
            "since_utc": datetime.datetime.now(UTC),
        }
        await interaction.response.send_message(
            f"💤 You are now marked **AFK**: **{clean_reason}**", ephemeral=True
        )

    async def build_recap_embed(self, guild: discord.Guild, period: dict, heading: str, custom_msg: str = "") -> discord.Embed:
        now_utc = datetime.datetime.now(UTC)
        logged = await db.get_vc_interval_totals(guild.id, period["start_utc"], period["end_utc"])
        tracker_cog: Optional[VCTrackerCog] = self.bot.get_cog("VC Tracker & Challenges")
        live_ov = tracker_cog._compute_live_overlap_for_window(guild.id, period["start_utc"], period["end_utc"], now_utc) if tracker_cog else {}

        totals: dict[int, dict[str, int]] = {}
        for uid in set(logged.keys()) | set(live_ov.keys()):
            a = logged.get(uid, {})
            b = live_ov.get(uid, {})
            totals[uid] = {
                "total": a.get("total", 0) + b.get("total", 0),
                "cam": a.get("cam", 0) + b.get("cam", 0) + a.get("ss", 0) + b.get("ss", 0) + a.get("cam_ss", 0) + b.get("cam_ss", 0),
            }

        server_total_sec = sum(v["total"] for v in totals.values())
        server_acc_sec = sum(v["cam"] for v in totals.values())
        ranked = sorted([(uid, v["total"]) for uid, v in totals.items() if v["total"] > 0], key=lambda x: x[1], reverse=True)

        medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
        top_lines = []
        for idx, (uid, sec) in enumerate(ranked[:5]):
            m = guild.get_member(uid)
            name = discord.utils.escape_markdown(m.display_name) if m else f"<@{uid}>"
            top_lines.append(f"{medals[idx]} **{name}** — `{format_seconds(sec)}` ({format_hours_decimal(sec)})")

        streaks = await db.get_all_streaks_for_guild(guild.id)
        top_streaks = sorted([s for s in streaks if int(s["current_streak"]) > 0], key=lambda x: int(x["current_streak"]), reverse=True)[:3]
        streak_lines = [f"🔥 <@{s['user_id']}> — **{s['current_streak']}** day(s)" for s in top_streaks] or ["*No active streaks yet*"]

        diaries = await db.get_all_diaries_for_guild(guild.id)
        top_diaries = sorted([d for d in diaries if int(d["entry_count"]) > 0], key=lambda x: int(x["entry_count"]), reverse=True)[:3]
        diary_lines = [f"📔 <@{d['user_id']}> — **{d['entry_count']}** entries (`{d['diary_streak']}d` streak)" for d in top_diaries] or ["*No diary entries yet*"]

        desc = f"**Period (IST):** `{period['label']}`"
        if custom_msg:
            desc = f"{custom_msg}\n\n{desc}"

        embed = discord.Embed(title=heading, description=desc, color=0xF1C40F, timestamp=now_utc)
        embed.add_field(
            name="📊 Server Totals",
            value=(
                f"⏱️ **Total Focus Time:** `{format_seconds(server_total_sec)}` ({format_hours_decimal(server_total_sec)})\n"
                f"🎥 **Cam / SS Accountability:** `{format_seconds(server_acc_sec)}` ({format_hours_decimal(server_acc_sec)})\n"
                f"👥 **Active Studiers:** `{len(ranked)}`"
            ),
            inline=False,
        )
        embed.add_field(name="🏆 Top Studiers", value="\n".join(top_lines) if top_lines else "*No study sessions recorded.*", inline=False)
        embed.add_field(name="🔥 Top Study Streaks", value="\n".join(streak_lines), inline=True)
        embed.add_field(name="📔 Top Focus Diarists", value="\n".join(diary_lines), inline=True)
        embed.set_footer(text=f"{guild.name} • Automated IST Recap")
        return embed

    @tasks.loop(minutes=1)
    async def scheduled_recap_loop(self):
        now_ist = get_ist_now()
        for guild in self.bot.guilds:
            s = await db.get_guild_settings(guild.id)

            w_ch_id = s.get("weekly_recap_channel_id")
            if w_ch_id:
                w_day = int(s.get("weekly_recap_day", 6))
                w_hr = int(s.get("weekly_recap_hour", 21))
                w_min = int(s.get("weekly_recap_minute", 0))
                w_key = get_ist_week_str(now_ist)
                if now_ist.weekday() == w_day and now_ist.hour == w_hr and now_ist.minute == w_min and s.get("weekly_recap_last_key") != w_key:
                    ch = guild.get_channel(int(w_ch_id))
                    if isinstance(ch, discord.TextChannel):
                        period = resolve_custom_ist_period("this week")
                        embed = await self.build_recap_embed(guild, period, "📅 Weekly Study & Accountability Recap", s.get("weekly_recap_custom_msg", ""))
                        ping = f"<@&{s['weekly_recap_ping_role_id']}>" if s.get("weekly_recap_ping_role_id") else None
                        try:
                            await ch.send(content=ping, embed=embed)
                            await db.update_guild_setting(guild.id, "weekly_recap_last_key", w_key)
                        except discord.HTTPException:
                            pass

            m_ch_id = s.get("monthly_recap_channel_id")
            if m_ch_id:
                m_day = int(s.get("monthly_recap_day", 0))
                m_hr = int(s.get("monthly_recap_hour", 21))
                m_min = int(s.get("monthly_recap_minute", 0))
                tomorrow_ist = now_ist + datetime.timedelta(days=1)
                is_last_day = tomorrow_ist.day == 1
                day_matches = is_last_day if m_day == 0 else (now_ist.day == m_day)
                m_key = get_ist_month_str(now_ist)
                if day_matches and now_ist.hour == m_hr and now_ist.minute == m_min and s.get("monthly_recap_last_key") != m_key:
                    ch = guild.get_channel(int(m_ch_id))
                    if isinstance(ch, discord.TextChannel):
                        period_query = "last month" if (m_day == 1 and now_ist.day == 1) else "this month"
                        period = resolve_custom_ist_period(period_query)
                        embed = await self.build_recap_embed(guild, period, "🗓️ Monthly Study & Accountability Recap", s.get("monthly_recap_custom_msg", ""))
                        ping = f"<@&{s['monthly_recap_ping_role_id']}>" if s.get("monthly_recap_ping_role_id") else None
                        try:
                            await ch.send(content=ping, embed=embed)
                            await db.update_guild_setting(guild.id, "monthly_recap_last_key", m_key)
                        except discord.HTTPException:
                            pass

    @scheduled_recap_loop.before_loop
    async def before_recap_loop(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="recap-setup", description="Admin: Configure customizable Weekly & Monthly IST automated recaps")
    @app_commands.guild_only()
    @app_commands.choices(
        recap_type=[
            app_commands.Choice(name="Weekly Recap", value="weekly"),
            app_commands.Choice(name="Monthly Recap", value="monthly"),
        ]
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def recap_setup_cmd(
        self,
        interaction: discord.Interaction,
        recap_type: str,
        channel: discord.TextChannel,
        day: app_commands.Range[int, 0, 28] = 0,
        time_ist: str = "21:00",
        ping_role: Optional[discord.Role] = None,
        custom_message: str = "",
        send_now: bool = False,
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        try:
            hr_s, min_s = time_ist.strip().split(":")
            hr, mn = int(hr_s), int(min_s)
            if not (0 <= hr <= 23 and 0 <= mn <= 59):
                raise ValueError
        except ValueError:
            return await interaction.response.send_message("❌ Invalid `time_ist`. Use 24h `HH:MM` (e.g. `21:00`).", ephemeral=True)

        gid = interaction.guild.id
        if recap_type == "weekly":
            w_day = min(6, day)
            await db.update_guild_setting(gid, "weekly_recap_channel_id", channel.id)
            await db.update_guild_setting(gid, "weekly_recap_day", w_day)
            await db.update_guild_setting(gid, "weekly_recap_hour", hr)
            await db.update_guild_setting(gid, "weekly_recap_minute", mn)
            await db.update_guild_setting(gid, "weekly_recap_ping_role_id", ping_role.id if ping_role else None)
            await db.update_guild_setting(gid, "weekly_recap_custom_msg", custom_message[:400])
            day_names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
            sched_txt = f"Every **{day_names[w_day]}** at **{hr:02d}:{mn:02d} IST**"
        else:
            await db.update_guild_setting(gid, "monthly_recap_channel_id", channel.id)
            await db.update_guild_setting(gid, "monthly_recap_day", day)
            await db.update_guild_setting(gid, "monthly_recap_hour", hr)
            await db.update_guild_setting(gid, "monthly_recap_minute", mn)
            await db.update_guild_setting(gid, "monthly_recap_ping_role_id", ping_role.id if ping_role else None)
            await db.update_guild_setting(gid, "monthly_recap_custom_msg", custom_message[:400])
            day_lbl = "Last day of every month" if day == 0 else f"Day {day} of every month"
            sched_txt = f"**{day_lbl}** at **{hr:02d}:{mn:02d} IST**"

        if send_now:
            period = resolve_custom_ist_period("this week" if recap_type == "weekly" else "this month")
            heading = "📅 Weekly Study & Accountability Recap" if recap_type == "weekly" else "🗓️ Monthly Study & Accountability Recap"
            embed = await self.build_recap_embed(interaction.guild, period, heading, custom_message[:400])
            await channel.send(content=ping_role.mention if ping_role else None, embed=embed)

        await interaction.response.send_message(
            f"✅ **{recap_type.capitalize()} Recap Configured!** Channel: {channel.mention} • {sched_txt}", ephemeral=True
        )

    @app_commands.command(name="bonus-rule", description="Admin: Add, list, or clear custom economy multipliers & streak milestone bonuses")
    @app_commands.guild_only()
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Add Custom Bonus Rule", value="add"),
            app_commands.Choice(name="List Active Bonus Rules", value="list"),
            app_commands.Choice(name="Clear All Custom Bonus Rules", value="clear"),
        ],
        rule_type=[
            app_commands.Choice(name="Weekend Multiplier (Sat & Sun IST)", value="weekend"),
            app_commands.Choice(name="Daily Happy Hour Multiplier (IST)", value="happy_hour"),
            app_commands.Choice(name="Streak Milestone Coin Bonus", value="streak_milestone"),
        ],
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def bonus_rule_cmd(
        self,
        interaction: discord.Interaction,
        action: str,
        rule_type: str = "weekend",
        multiplier: app_commands.Range[float, 1.05, 5.0] = 1.5,
        start_hour: app_commands.Range[int, 0, 23] = 20,
        end_hour: app_commands.Range[int, 0, 23] = 23,
        milestone_days: app_commands.Range[int, 1, 365] = 7,
        bonus_coins: app_commands.Range[int, 10, 100000] = 250,
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        gid = interaction.guild.id
        settings = await db.get_guild_settings(gid)
        rules = list(settings.get("custom_economy_rules") or [])

        if action == "list":
            if not rules:
                return await interaction.response.send_message("📭 No custom economy bonus rules configured yet.", ephemeral=True)
            lines = []
            for idx, r in enumerate(rules, start=1):
                if r["type"] == "weekend":
                    lines.append(f"`#{idx}` **Weekend Multiplier:** `{r['multiplier']}x` on Sat & Sun (IST)")
                elif r["type"] == "happy_hour":
                    lines.append(f"`#{idx}` **Happy Hour:** `{r['multiplier']}x` (`{r['start_hour']:02d}:00–{r['end_hour']:02d}:59 IST`)")
                elif r["type"] == "streak_milestone":
                    lines.append(f"`#{idx}` **Streak Milestone:** `+{r['bonus']:,}` coins at `{r['days']}`-day streak")
            return await interaction.response.send_message(
                embed=discord.Embed(title="⚙️ Custom Economy Bonus Rules", description="\n".join(lines), color=0xF1C40F), ephemeral=True
            )

        if action == "clear":
            await db.update_guild_setting(gid, "custom_economy_rules", [])
            return await interaction.response.send_message("🧹 Cleared all custom economy bonus rules.", ephemeral=True)

        if rule_type == "weekend":
            rules = [r for r in rules if r.get("type") != "weekend"]
            rules.append({"type": "weekend", "multiplier": round(float(multiplier), 2)})
            summary = f"**Weekend Multiplier (`{multiplier}x`)** on Saturdays & Sundays (IST)"
        elif rule_type == "happy_hour":
            rules.append({"type": "happy_hour", "multiplier": round(float(multiplier), 2), "start_hour": int(start_hour), "end_hour": int(end_hour)})
            summary = f"**Happy Hour (`{multiplier}x`)** `{start_hour:02d}:00–{end_hour:02d}:59 IST`"
        else:
            rules = [r for r in rules if not (r.get("type") == "streak_milestone" and int(r.get("days", 0)) == int(milestone_days))]
            rules.append({"type": "streak_milestone", "days": int(milestone_days), "bonus": int(bonus_coins)})
            summary = f"**Streak Milestone (`+{bonus_coins:,}` coins)** at **{milestone_days}-day** streak"

        await db.update_guild_setting(gid, "custom_economy_rules", rules)
        await interaction.response.send_message(f"✅ Added custom economy rule: {summary}!", ephemeral=True)

    @app_commands.command(name="buy-freeze", description="Buy a Streak Freeze shield with coins to protect your daily study streak")
    @app_commands.guild_only()
    async def buy_freeze_cmd(self, interaction: discord.Interaction, quantity: app_commands.Range[int, 1, 5] = 1):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        gid = interaction.guild.id
        uid = interaction.user.id
        settings = await db.get_guild_settings(gid)
        unit_price = int(settings.get("streak_freeze_price", 300))
        total_cost = unit_price * quantity

        wallet = await db.get_wallet(gid, uid)
        if int(wallet["balance"]) < total_cost:
            return await interaction.response.send_message(
                f"❌ Insufficient coins! `{quantity}` Streak Freeze(s) cost **{total_cost:,}** coins (you have **{wallet['balance']:,}**).",
                ephemeral=True,
            )

        new_bal = await db.add_coins(gid, uid, -total_cost)
        new_freezes = await db.add_streak_freezes(gid, uid, quantity)
        await interaction.response.send_message(
            f"🛡️ Purchased **{quantity}** Streak Freeze(s) for **{total_cost:,}** coins! Stocked: `{new_freezes}` • Balance: `{new_bal:,}`.",
            ephemeral=True,
        )

    @app_commands.command(name="profile", description="View an all-in-one study, rank, streak, coins, diary & buddy profile card")
    @app_commands.guild_only()
    async def profile_cmd(self, interaction: discord.Interaction, member: Optional[discord.Member] = None):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        target = member or interaction.user
        gid = interaction.guild.id
        stats = await db.get_user_vc_stats(gid, target.id)
        streak = await db.get_user_streak(gid, target.id)
        wallet = await db.get_wallet(gid, target.id)
        diary = await db.get_user_diary(gid, target.id)
        tasks_list = await db.get_tasks(gid, target.id)
        buddy = await db.get_buddy_pair(gid, target.id)
        tiers = await db.get_voice_ranks(gid)

        tracker_cog: Optional[VCTrackerCog] = self.bot.get_cog("VC Tracker & Challenges")
        live_total = 0
        if tracker_cog:
            live_map = await tracker_cog._compute_live_pending_by_timeframe(gid, datetime.datetime.now(UTC))
            live_total = live_map.get(target.id, {}).get("total", 0)

        total_sec = int(stats["total_seconds"]) + live_total
        cur_tier, next_tier, cur_hours = compute_rank_standing(total_sec, tiers)
        rank_txt = f"{cur_tier.get('badge', '🏅')} <@&{cur_tier['role_id']}>" if cur_tier else "Unranked"
        if next_tier:
            rank_txt += f"\n`{build_progress_bar(cur_hours, float(next_tier['required_hours']), 10)}` (`{cur_hours:.1f}h / {float(next_tier['required_hours']):g}h`)"

        completed_tasks = sum(1 for t in tasks_list if t["completed"])
        buddy_txt = "None (`/buddy pair`)"
        if buddy:
            pid = buddy["user_b"] if buddy["user_a"] == target.id else buddy["user_a"]
            buddy_txt = f"<@{pid}> (**{buddy['coop_streak']}d** co-op streak)"

        embed = discord.Embed(title=f"🪪 Study Profile — {target.display_name}", color=0x5865F2)
        embed.set_thumbnail(url=target.display_avatar.url)
        embed.add_field(name="⏱️ Total Study Time", value=f"**{format_seconds(total_sec)}** ({format_hours_decimal(total_sec)})", inline=True)
        embed.add_field(name="🪙 Coin Wallet", value=f"**{wallet['balance']:,}** coins", inline=True)
        embed.add_field(name="🔥 Study Streak", value=f"**{streak['current_streak']}d** (Best: `{streak['longest_streak']}d` • 🛡️ `{streak.get('freeze_count', 0)}`)", inline=True)
        embed.add_field(name="🎖️ Voice Rank", value=rank_txt, inline=False)
        embed.add_field(
            name="📔 Focus Diary & Tasks",
            value=f"**Diary Entries:** `{diary['entry_count'] if diary else 0}` (`{diary['diary_streak'] if diary else 0}d` streak)\n**Tasks Done:** `{completed_tasks}/{len(tasks_list)}`",
            inline=True,
        )
        embed.add_field(name="🤝 Study Buddy", value=buddy_txt, inline=True)
        await interaction.response.send_message(embed=embed)

    async def _compute_quest_progress(self, guild: discord.Guild, user: discord.abc.User) -> dict:
        gid = guild.id
        uid = user.id
        now_utc = datetime.datetime.now(UTC)
        stats = await db.get_user_vc_stats(gid, uid)
        diary = await db.get_user_diary(gid, uid)
        tasks_list = await db.get_tasks(gid, uid)
        tracker_cog: Optional[VCTrackerCog] = self.bot.get_cog("VC Tracker & Challenges")
        live = {}
        live_today_ov = {}
        if tracker_cog:
            live_map = await tracker_cog._compute_live_pending_by_timeframe(gid, now_utc)
            live = live_map.get(uid, {})
            today_p = resolve_custom_ist_period("today")
            live_today_ov = tracker_cog._compute_live_overlap_for_window(gid, today_p["start_utc"], today_p["end_utc"], now_utc).get(uid, {})

        today_p = resolve_custom_ist_period("today")
        today_logged = (await db.get_vc_interval_totals(gid, today_p["start_utc"], today_p["end_utc"], user_id=uid)).get(uid, {})

        daily_vc = int(stats["daily_seconds"]) + live.get("today", 0)
        weekly_vc = int(stats["weekly_seconds"]) + live.get("weekly", 0)
        daily_cam_ss = (
            today_logged.get("cam", 0)
            + today_logged.get("ss", 0)
            + today_logged.get("cam_ss", 0)
            + live_today_ov.get("cam", 0)
            + live_today_ov.get("ss", 0)
            + live_today_ov.get("cam_ss", 0)
        )
        daily_diary = 1 if (diary and diary.get("last_entry_date") == get_ist_date_str()) else 0
        completed_tasks = sum(1 for t in tasks_list if t["completed"])

        return {
            "daily_vc": daily_vc,
            "daily_cam_ss": daily_cam_ss,
            "daily_diary": daily_diary,
            "weekly_vc": weekly_vc,
            "completed_tasks": completed_tasks,
        }

    async def build_quests_embed(self, guild: discord.Guild, user: discord.abc.User) -> tuple[discord.Embed, list[str]]:
        qstate = await db.get_user_quests_state(guild.id, user.id)
        progress = await self._compute_quest_progress(guild, user)
        claimable: list[str] = []

        def fmt_group(group_key: str, claimed_list: list[str]) -> str:
            lines = []
            for q in QUEST_DEFINITIONS[group_key]:
                cur = progress.get(q["metric"], 0)
                tgt = q["target"]
                done = cur >= tgt
                claimed = q["id"] in claimed_list
                if done and not claimed:
                    claimable.append(q["id"])
                status = "✅ Claimed" if claimed else ("🎁 **READY TO CLAIM!**" if done else f"`{min(cur, tgt)}/{tgt}`")
                lines.append(f"• **{q['title']}** (`+{q['reward']}` coins) — {status}")
            return "\n".join(lines)

        embed = discord.Embed(
            title=f"🎯 Daily & Weekly Study Quests — {user.display_name}",
            description="Complete study goals and click **Claim Completed Quests** below for bonus coins!",
            color=0x57F287,
        )
        embed.add_field(name="☀️ Daily Quests (Resets 00:00 IST)", value=fmt_group("daily", qstate["daily_claimed_json"]), inline=False)
        embed.add_field(name="📅 Weekly Quests (Resets Monday IST)", value=fmt_group("weekly", qstate["weekly_claimed_json"]), inline=False)
        return embed, claimable

    async def claim_ready_quests(self, guild: discord.Guild, user: discord.abc.User) -> tuple[int, int]:
        qstate = await db.get_user_quests_state(guild.id, user.id)
        progress = await self._compute_quest_progress(guild, user)
        total_reward = 0
        claimed_count = 0

        for q in QUEST_DEFINITIONS["daily"]:
            if q["id"] not in qstate["daily_claimed_json"] and progress.get(q["metric"], 0) >= q["target"]:
                qstate["daily_claimed_json"].append(q["id"])
                total_reward += q["reward"]
                claimed_count += 1

        for q in QUEST_DEFINITIONS["weekly"]:
            if q["id"] not in qstate["weekly_claimed_json"] and progress.get(q["metric"], 0) >= q["target"]:
                qstate["weekly_claimed_json"].append(q["id"])
                total_reward += q["reward"]
                claimed_count += 1

        if claimed_count > 0:
            await db.save_user_quests_state(guild.id, user.id, qstate)
            await db.add_coins(guild.id, user.id, total_reward)
        return total_reward, claimed_count

    @app_commands.command(name="quests", description="View and claim your Daily & Weekly Study Quests for bonus coins")
    @app_commands.guild_only()
    async def quests_cmd(self, interaction: discord.Interaction):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        embed, claimable = await self.build_quests_embed(interaction.guild, interaction.user)
        view = QuestsClaimView(interaction.guild.id, interaction.user.id, claimable)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @app_commands.command(name="studying", description="See who is currently studying live across tracked VCs")
    @app_commands.guild_only()
    async def studying_cmd(self, interaction: discord.Interaction):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        tracker_cog: Optional[VCTrackerCog] = self.bot.get_cog("VC Tracker & Challenges")
        now_utc = datetime.datetime.now(UTC)
        live_sessions = []
        if tracker_cog:
            for (gid, uid), sess in list(tracker_cog.active_sessions.items()):
                if gid == interaction.guild.id:
                    elapsed = int((now_utc - datetime.datetime.fromtimestamp(sess["session_start"], tz=UTC)).total_seconds())
                    live_sessions.append((uid, sess["channel_id"], sess["bucket"], elapsed))

        if not live_sessions:
            return await interaction.response.send_message("😴 Nobody is currently in a tracked study VC.", ephemeral=True)

        mode_badges = {"plain": "🎧 Plain VC", "cam": "📹 Cam On", "ss": "🖥️ Screen Share", "cam_ss": "🎥 Cam + SS"}
        lines = [
            f"• <@{uid}> in <#{cid}> — **{mode_badges.get(bucket, 'VC')}** (`{format_seconds(elapsed)}`)"
            for uid, cid, bucket, elapsed in sorted(live_sessions, key=lambda x: x[3], reverse=True)
        ]
        await interaction.response.send_message(
            embed=discord.Embed(title=f"🟢 Currently Studying in {interaction.guild.name} ({len(live_sessions)})", description="\n".join(lines[:25]), color=0x57F287)
        )

    @app_commands.command(name="buddy", description="Pair up with a Study Buddy to build a shared Co-op Streak & earn bonus coins")
    @app_commands.guild_only()
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Pair with a Study Buddy", value="pair"),
            app_commands.Choice(name="View Buddy Co-op Status", value="status"),
            app_commands.Choice(name="Unpair Study Buddy", value="unpair"),
        ]
    )
    async def buddy_cmd(
        self,
        interaction: discord.Interaction,
        action: str = "status",
        partner: Optional[discord.Member] = None,
    ):
        if not interaction.guild:
            return await interaction.response.send_message("❌ Use this command in a server.", ephemeral=True)
        gid = interaction.guild.id
        uid = interaction.user.id

        if action == "unpair":
            removed = await db.remove_buddy_pair(gid, uid)
            return await interaction.response.send_message(
                "💔 Unpaired your Study Buddy." if removed else "ℹ️ You don't have a Study Buddy.", ephemeral=True
            )

        if action == "pair":
            if not partner or partner.bot or partner.id == uid:
                return await interaction.response.send_message("❌ Select another human member as your Study Buddy.", ephemeral=True)
            await db.set_buddy_pair(gid, uid, partner.id)
            return await interaction.response.send_message(
                f"🤝 {interaction.user.mention} & {partner.mention} are now **Study Buddies**! "
                "Hit your daily IST study goal together for **+1 Co-op Streak** & **+75 coins** each!"
            )

        pair = await db.get_buddy_pair(gid, uid)
        if not pair:
            return await interaction.response.send_message("ℹ️ Pair up first using `/buddy action:Pair partner:@Friend`.", ephemeral=True)
        pid = pair["user_b"] if pair["user_a"] == uid else pair["user_a"]
        await interaction.response.send_message(
            embed=discord.Embed(
                title="🤝 Study Buddy Co-op Status",
                description=(
                    f"**Partners:** {interaction.user.mention} & <@{pid}>\n"
                    f"**Shared Co-op Streak:** 🔥 **{pair['coop_streak']}** day(s)\n"
                    f"**Last Co-op Date (IST):** `{pair['last_coop_date'] or 'None yet'}`"
                ),
                color=0x5865F2,
            )
        )


# ==============================================================================
# SECTION 16: INTERACTIVE /HELP COMMAND COG
# ==============================================================================

class HelpCog(commands.Cog, name="Help"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="help", description="Browse all bot commands and features")
    async def help_cmd(self, interaction: discord.Interaction):
        embed = discord.Embed(
            title="📚 Study, Focus, Economy & Server Toolset — Command Guide",
            description="All slash commands available on the server:",
            color=0x5865F2,
        )
        embed.add_field(
            name="⏱️ Study Tracking & Ranks",
            value="`/stats` • `/leaderboard` • `/streak` • `/ranks` • `/studying` • `/challenge-vc-setup` • `/challenge-stats` • `/untracked` • `/tracker-adjust` • `/auditlog-setup`",
            inline=False,
        )
        embed.add_field(
            name="🪙 Economy, Shop & Quests",
            value="`/balance` • `/daily` • `/pay` • `/shop` • `/buy` • `/buy-freeze` • `/quests` • `/profile` • `/buddy` • `/economy-rates` • `/bonus-rule`",
            inline=False,
        )
        embed.add_field(
            name="🍅 Pomodoro, Tasks, Diaries & Focus",
            value="`/pomodoro` • `/task` • `/diary` • `/focus` • `/focus-setup` • `/tempvoice-setup` • `/afk`",
            inline=False,
        )
        embed.add_field(
            name="🛠️ Server Builder, ModMail & Recaps",
            value="`/announce` • `/embed` • `/rolepanel` • `/modmail-setup` • `/recap-setup`",
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)


# ==============================================================================
# SECTION 17: BOT CLIENT & ENTRYPOINT
# ==============================================================================

class StudyCompanionBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.guilds = True
        intents.members = True
        intents.voice_states = True
        intents.messages = True
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents)
        self._startup_done = False

    async def setup_hook(self):
        await db.connect()

        # Register persistent views
        self.add_view(TempVoiceControlView(self))
        self.add_view(TaskListView())
        self.add_view(DiaryControlView(self))
        self.add_view(ModMailCloseView())

        # Add cogs
        await self.add_cog(VCTrackerCog(self))
        await self.add_cog(VoiceRanksCog(self))
        await self.add_cog(EconomyShopCog(self))
        await self.add_cog(StreaksCog(self))
        await self.add_cog(TempVoiceCog(self))
        await self.add_cog(PomodoroTasksCog(self))
        await self.add_cog(FocusDiariesCog(self))
        await self.add_cog(ServerBuilderCog(self))
        await self.add_cog(RoleAndFocusCog(self))
        await self.add_cog(ModMailCog(self))
        await self.add_cog(CommunityExtrasCog(self))
        await self.add_cog(HelpCog(self))

        try:
            synced = await self.tree.sync()
            print(f"[Slash Commands] Synced {len(synced)} command(s) globally.")
        except Exception as exc:
            print(f"[Slash Commands ERROR] Failed to sync commands: {exc}")

    async def on_ready(self):
        if not self._startup_done:
            self._startup_done = True

            vc_cog: Optional[VCTrackerCog] = self.get_cog("VC Tracker & Challenges")
            if vc_cog:
                await vc_cog.recover_and_reconcile_on_startup()

            tv_cog: Optional[TempVoiceCog] = self.get_cog("TempVoice")
            if tv_cog:
                await tv_cog.cleanup_empty_temp_vcs_on_startup()

            shop_cog: Optional[EconomyShopCog] = self.get_cog("Economy & Role Shop")
            if shop_cog:
                await shop_cog.sweep_expired_rentals()

            sb_cog: Optional[ServerBuilderCog] = self.get_cog("Announcements & Embed Studio")
            if sb_cog:
                await sb_cog.register_persistent_info_hubs()

            rf_cog: Optional[RoleAndFocusCog] = self.get_cog("Reaction Roles & Focus Mode")
            if rf_cog:
                await rf_cog.register_persistent_role_panels()

        print(f"Logged in as {self.user} (ID: {self.user.id}) • Status: Online & Ready!")

    async def close(self):
        await db.close()
        await super().close()


def main():
    token = (os.environ.get("DISCORD_TOKEN") or "").strip()
    if not token:
        raise RuntimeError("DISCORD_TOKEN environment variable is missing!")
    start_keep_alive_server()
    bot = StudyCompanionBot()
    bot.run(token)


if __name__ == "__main__":
    main()
