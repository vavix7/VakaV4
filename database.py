import json
import sqlite3
from datetime import datetime
from typing import Optional


class Database:
    """SQLite storage with additive, non-destructive migrations."""

    def __init__(self, path: str):
        self.path = path
        self.conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self._create_tables()
        self._migrate()

    def _now(self):
        return datetime.now().isoformat(timespec="seconds")

    def _table_columns(self, table: str):
        return {row["name"] for row in self.conn.execute(f"PRAGMA table_info({table})").fetchall()}

    def _add_missing_columns(self, table: str, columns: dict):
        existing = self._table_columns(table)
        for col, col_type in columns.items():
            if col not in existing:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_type}")

    def _create_tables(self):
        c = self.conn.cursor()
        now = self._now()
        c.execute("""
            CREATE TABLE IF NOT EXISTS players (
                player_id TEXT PRIMARY KEY,
                nick TEXT NOT NULL,
                telegram_id INTEGER UNIQUE,
                telegram_username TEXT,
                total_activity INTEGER NOT NULL DEFAULT 0,
                weeks_count INTEGER NOT NULL DEFAULT 0,
                region TEXT,
                level INTEGER DEFAULT 0,
                likes INTEGER DEFAULT 0,
                avatar_url TEXT,
                guild_id TEXT,
                guild_name TEXT,
                guild_level INTEGER DEFAULT 0,
                guild_members INTEGER DEFAULT 0,
                guild_capacity INTEGER DEFAULT 0,
                guild_owner TEXT,
                api_data TEXT,
                is_banned BOOLEAN DEFAULT 0,
                last_api_check TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS weeks (
                week_start TEXT PRIMARY KEY,
                week_end TEXT NOT NULL,
                total_activity INTEGER NOT NULL DEFAULT 0,
                players_count INTEGER NOT NULL DEFAULT 0,
                published INTEGER NOT NULL DEFAULT 0,
                publish_requested_at TEXT,
                publish_confirmed_at TEXT,
                published_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS week_players (
                week_start TEXT NOT NULL,
                player_id TEXT NOT NULL,
                nick TEXT NOT NULL,
                activity INTEGER NOT NULL DEFAULT 0,
                rank_name TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (week_start, player_id)
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS rewards (
                reward_id INTEGER PRIMARY KEY AUTOINCREMENT,
                week_start TEXT NOT NULL,
                player_id TEXT NOT NULL,
                reward_type TEXT NOT NULL,
                required_activity INTEGER NOT NULL,
                actual_activity INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'earned',
                awarded_at TEXT,
                awarded_by INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(week_start, player_id)
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                actor_id INTEGER,
                action TEXT NOT NULL,
                details TEXT
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_players_telegram ON players(telegram_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_week_players_week ON week_players(week_start)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_week_players_player ON week_players(player_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_rewards_week ON rewards(week_start)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_rewards_status ON rewards(status)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_logs_created ON logs(created_at DESC)")
        c.execute("""
            CREATE TABLE IF NOT EXISTS referrals (
                telegram_id INTEGER PRIMARY KEY,
                referrer_telegram_id INTEGER,
                referrer_player_id TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                completed_at TEXT,
                UNIQUE(telegram_id)
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS referral_links (
                telegram_id INTEGER PRIMARY KEY,
                invite_link TEXT UNIQUE,
                created_at TEXT NOT NULL
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS coin_balances (
                telegram_id INTEGER PRIMARY KEY,
                coins INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS coin_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                reason TEXT NOT NULL,
                created_at TEXT NOT NULL,
                meta TEXT
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS moderation_warnings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                admin_id INTEGER NOT NULL,
                reason TEXT NOT NULL,
                points INTEGER NOT NULL DEFAULT 1,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS moderation_bans (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                admin_id INTEGER NOT NULL,
                reason TEXT,
                banned_until TEXT,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                PRIMARY KEY(chat_id,user_id)
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS shop_requests (
                request_id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                request_type TEXT NOT NULL,
                coins_cost INTEGER NOT NULL,
                reward_amount INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                handled_at TEXT,
                handled_by INTEGER
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_shop_requests_status ON shop_requests(status,request_id DESC)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_referrals_referrer ON referrals(referrer_telegram_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_coin_tx_user ON coin_transactions(telegram_id,id DESC)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_warn_user ON moderation_warnings(chat_id,user_id,id DESC)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_bans_chat ON moderation_bans(chat_id,active)")
        c.execute("CREATE TABLE IF NOT EXISTS admin_roles (telegram_id INTEGER PRIMARY KEY, role_level INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_admin_roles_level ON admin_roles(role_level)")
        self.conn.commit()

    def _migrate(self):
        # Additive migration: never delete existing rows.
        player_columns_before = self._table_columns("players")
        self._add_missing_columns("players", {
            "telegram_username": "TEXT", "total_activity": "INTEGER NOT NULL DEFAULT 0",
            "weeks_count": "INTEGER NOT NULL DEFAULT 0", "region": "TEXT", "level": "INTEGER DEFAULT 0",
            "likes": "INTEGER DEFAULT 0", "avatar_url": "TEXT", "guild_id": "TEXT", "guild_name": "TEXT",
            "guild_level": "INTEGER DEFAULT 0", "guild_members": "INTEGER DEFAULT 0",
            "guild_capacity": "INTEGER DEFAULT 0", "guild_owner": "TEXT", "api_data": "TEXT",
            "is_banned": "BOOLEAN DEFAULT 0", "last_api_check": "TEXT",
            "created_at": "TEXT", "updated_at": "TEXT",
        })
        self._add_missing_columns("weeks", {
            "week_end": "TEXT", "total_activity": "INTEGER NOT NULL DEFAULT 0",
            "players_count": "INTEGER NOT NULL DEFAULT 0", "published": "INTEGER NOT NULL DEFAULT 0",
            "publish_requested_at": "TEXT", "publish_confirmed_at": "TEXT", "publish_started_at": "TEXT", "published_at": "TEXT",
            "created_at": "TEXT", "updated_at": "TEXT",
        })
        self._add_missing_columns("week_players", {
            "nick": "TEXT", "activity": "INTEGER NOT NULL DEFAULT 0",
            "rank_name": "TEXT", "created_at": "TEXT", "updated_at": "TEXT",
        })
        self._add_missing_columns("rewards", {
            "week_start": "TEXT", "player_id": "TEXT", "reward_type": "TEXT",
            "required_activity": "INTEGER DEFAULT 0", "actual_activity": "INTEGER DEFAULT 0",
            "status": "TEXT DEFAULT 'earned'", "awarded_at": "TEXT", "awarded_by": "INTEGER",
            "created_at": "TEXT", "updated_at": "TEXT",
        })
        self._add_missing_columns("logs", {
            "created_at": "TEXT", "actor_id": "INTEGER", "action": "TEXT", "details": "TEXT",
        })
        now = self._now()
        self.conn.execute("UPDATE players SET created_at=COALESCE(created_at, ?), updated_at=COALESCE(updated_at, ?)", (now, now))
        self.conn.execute("UPDATE weeks SET created_at=COALESCE(created_at, ?), updated_at=COALESCE(updated_at, ?)", (now, now))
        self.conn.execute("UPDATE week_players SET created_at=COALESCE(created_at, ?), updated_at=COALESCE(updated_at, ?)", (now, now))
        # If lifetime fields were newly introduced, reconstruct them from the weekly history.
        if "total_activity" not in player_columns_before:
            self.conn.execute("""
                UPDATE players SET total_activity = COALESCE((
                    SELECT SUM(wp.activity) FROM week_players wp WHERE wp.player_id = players.player_id
                ), 0)
            """)
        if "weeks_count" not in player_columns_before:
            self.conn.execute("""
                UPDATE players SET weeks_count = COALESCE((
                    SELECT COUNT(*) FROM week_players wp WHERE wp.player_id = players.player_id
                ), 0)
            """)
        self.conn.execute("""
            UPDATE weeks SET
                total_activity=COALESCE((SELECT SUM(activity) FROM week_players wp WHERE wp.week_start=weeks.week_start),0),
                players_count=COALESCE((SELECT COUNT(*) FROM week_players wp WHERE wp.week_start=weeks.week_start),0),
                updated_at=?
        """, (now,))
        self.conn.execute("UPDATE weeks SET published=0,publish_started_at=NULL WHERE published=2 AND publish_started_at < datetime('now','-15 minutes')")
        self.conn.commit()

    # ---------------- players ----------------
    def get_player(self, player_id: str):
        return self.conn.execute("SELECT * FROM players WHERE player_id=?", (str(player_id),)).fetchone()

    def get_player_by_telegram(self, telegram_id: int):
        return self.conn.execute("SELECT * FROM players WHERE telegram_id=?", (int(telegram_id),)).fetchone()

    def get_players_count(self):
        return self.conn.execute("SELECT COUNT(*) FROM players").fetchone()[0]

    def get_players_page(self, limit: int, offset: int):
        return self.conn.execute("SELECT * FROM players ORDER BY nick COLLATE NOCASE LIMIT ? OFFSET ?", (limit, offset)).fetchall()

    def get_all_players(self):
        return self.conn.execute("SELECT * FROM players ORDER BY nick COLLATE NOCASE").fetchall()

    def update_telegram_username(self, telegram_id: int, username: Optional[str]):
        self.conn.execute("UPDATE players SET telegram_username=?, updated_at=? WHERE telegram_id=?", (username, self._now(), telegram_id))
        self.conn.commit()

    def _api_fields(self, api_data):
        api_data = api_data or {}
        return (
            api_data.get("region"), api_data.get("level", 0), api_data.get("likes", 0), api_data.get("avatar_url"),
            api_data.get("guild_id"), api_data.get("guild_name"), api_data.get("guild_level", 0),
            api_data.get("guild_members", 0), api_data.get("guild_capacity", 0), api_data.get("guild_owner"),
            json.dumps(api_data, ensure_ascii=False), 1 if api_data.get("is_banned") else 0, self._now()
        )

    def register_player(self, player_id: str, nick: str, telegram_id: int, telegram_username=None, api_data=None):
        player_id, nick = str(player_id).strip(), str(nick).strip()
        existing = self.get_player(player_id)
        existing_tg = self.get_player_by_telegram(telegram_id)
        if existing and existing["telegram_id"] and existing["telegram_id"] != telegram_id:
            raise ValueError("Этот Free Fire ID уже привязан к другому Telegram.")
        if not existing and existing_tg:
            raise ValueError("Этот Telegram уже привязан к другому Free Fire ID.")
        now = self._now()
        fields = self._api_fields(api_data)
        if existing:
            self.conn.execute("""UPDATE players SET nick=?, telegram_id=?, telegram_username=?, region=?, level=?, likes=?, avatar_url=?, guild_id=?, guild_name=?, guild_level=?, guild_members=?, guild_capacity=?, guild_owner=?, api_data=?, is_banned=?, last_api_check=?, updated_at=? WHERE player_id=?""",
                (nick, telegram_id, telegram_username, *fields, now, player_id))
        else:
            self.conn.execute("""INSERT INTO players(player_id,nick,telegram_id,telegram_username,total_activity,weeks_count,region,level,likes,avatar_url,guild_id,guild_name,guild_level,guild_members,guild_capacity,guild_owner,api_data,is_banned,last_api_check,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (player_id,nick,telegram_id,telegram_username,0,0,*fields,now,now))
        self.conn.commit()

    def add_or_update_player(self, player_id, nick, telegram_id=None, telegram_username=None, api_data=None):
        player_id, nick = str(player_id).strip(), str(nick).strip()
        existing = self.get_player(player_id)
        if existing:
            if telegram_id is not None:
                other = self.get_player_by_telegram(telegram_id)
                if other and other["player_id"] != player_id:
                    raise ValueError("Этот Telegram уже привязан к другому игроку.")
            self.conn.execute("UPDATE players SET nick=?, telegram_id=?, telegram_username=?, updated_at=? WHERE player_id=?", (nick,telegram_id,telegram_username,self._now(),player_id))
        else:
            now=self._now(); fields=self._api_fields(api_data)
            self.conn.execute("""INSERT INTO players(player_id,nick,telegram_id,telegram_username,total_activity,weeks_count,region,level,likes,avatar_url,guild_id,guild_name,guild_level,guild_members,guild_capacity,guild_owner,api_data,is_banned,last_api_check,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (player_id,nick,telegram_id,telegram_username,0,0,*fields,now,now))
        self.conn.commit()

    def update_player_profile(self, player_id: str, api_data: dict):
        p=self.get_player(player_id)
        if not p: raise ValueError("Игрок не найден.")
        now=self._now(); fields=self._api_fields(api_data)
        self.conn.execute("""UPDATE players SET nick=?,region=?,level=?,likes=?,avatar_url=?,guild_id=?,guild_name=?,guild_level=?,guild_members=?,guild_capacity=?,guild_owner=?,api_data=?,is_banned=?,last_api_check=?,updated_at=? WHERE player_id=?""",
            (api_data.get("nickname",p["nick"]),*fields,now,player_id))
        self.conn.commit()

    def unbind_player(self, player_id):
        self.conn.execute("UPDATE players SET telegram_id=NULL,telegram_username=NULL,updated_at=? WHERE player_id=?", (self._now(),str(player_id))); self.conn.commit()

    def delete_player(self, player_id):
        p=self.get_player(player_id)
        if not p: return False
        self.conn.execute("DELETE FROM players WHERE player_id=?", (str(player_id),)); self.conn.commit(); return True

    # ---------------- weeks ----------------
    def week_exists(self, week_start): return self.get_week(week_start) is not None
    def get_week(self, week_start): return self.conn.execute("SELECT * FROM weeks WHERE week_start=?",(week_start,)).fetchone()
    def get_latest_week(self): return self.conn.execute("SELECT * FROM weeks ORDER BY week_start DESC LIMIT 1").fetchone()
    def get_previous_week(self, week_start): return self.conn.execute("SELECT * FROM weeks WHERE week_start<? ORDER BY week_start DESC LIMIT 1",(week_start,)).fetchone()
    def get_history(self, limit=30): return self.conn.execute("SELECT * FROM weeks ORDER BY week_start DESC LIMIT ?",(limit,)).fetchall()
    def get_unpublished_completed_weeks(self,today): return self.conn.execute("SELECT * FROM weeks WHERE published=0 AND week_end<? ORDER BY week_start ASC",(today,)).fetchall()

    def save_week(self, week_start, week_end, entries):
        now = self._now()
        c = self.conn.cursor()
        try:
            c.execute("INSERT OR IGNORE INTO weeks(week_start,week_end,created_at,updated_at) VALUES(?,?,?,?)", (week_start, week_end, now, now))
            for e in entries:
                pid = str(e.player_id)
                p = self.get_player(pid)
                if not p:
                    c.execute("INSERT INTO players(player_id,nick,created_at,updated_at) VALUES(?,?,?,?)", (pid, e.nick, now, now))
                else:
                    c.execute("UPDATE players SET nick=?,updated_at=? WHERE player_id=?", (e.nick, now, pid))
                old = c.execute("SELECT activity FROM week_players WHERE week_start=? AND player_id=?", (week_start, pid)).fetchone()
                if old:
                    diff = int(e.activity) - int(old[0])
                    c.execute("UPDATE week_players SET nick=?,activity=?,rank_name=?,updated_at=? WHERE week_start=? AND player_id=?",
                              (e.nick, int(e.activity), None, now, week_start, pid))
                else:
                    diff = int(e.activity)
                    c.execute("INSERT INTO week_players(week_start,player_id,nick,activity,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                              (week_start, pid, e.nick, int(e.activity), now, now))
                    c.execute("UPDATE players SET weeks_count=weeks_count+1 WHERE player_id=?", (pid,))
                if diff:
                    c.execute("UPDATE players SET total_activity=MAX(0,total_activity+?),updated_at=? WHERE player_id=?", (diff, now, pid))
            self._recalculate_week(week_start, c)
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def add_activity(self, week_start, week_end, player_id, delta):
        player_id = str(player_id).strip()
        p = self.get_player(player_id)
        if not p:
            raise ValueError("Игрок с таким Free Fire ID не зарегистрирован.")
        delta = int(delta)
        now = self._now()
        c = self.conn.cursor()
        try:
            c.execute("INSERT OR IGNORE INTO weeks(week_start,week_end,created_at,updated_at) VALUES(?,?,?,?)", (week_start, week_end, now, now))
            row = c.execute("SELECT activity FROM week_players WHERE week_start=? AND player_id=?", (week_start, player_id)).fetchone()
            old = int(row[0]) if row else 0
            new = old + delta
            if new < 0:
                raise ValueError("Активность не может быть отрицательной.")
            if row:
                c.execute("UPDATE week_players SET activity=?,nick=?,updated_at=? WHERE week_start=? AND player_id=?", (new, p["nick"], now, week_start, player_id))
            else:
                c.execute("INSERT INTO week_players(week_start,player_id,nick,activity,created_at,updated_at) VALUES(?,?,?,?,?,?)", (week_start, player_id, p["nick"], new, now, now))
                c.execute("UPDATE players SET weeks_count=weeks_count+1 WHERE player_id=?", (player_id,))
            if delta:
                c.execute("UPDATE players SET total_activity=MAX(0,total_activity+?),updated_at=? WHERE player_id=?", (delta, now, player_id))
            self._recalculate_week(week_start, c)
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        return {"old_activity": old, "new_activity": new, "delta": delta, "total_activity": int(p["total_activity"] or 0) + delta}

    def set_week_activity(self, week_start, week_end, player_id, new_activity):
        player_id = str(player_id).strip()
        new_activity = int(new_activity)
        if new_activity < 0:
            raise ValueError("Активность не может быть отрицательной.")
        p = self.get_player(player_id)
        if not p:
            raise ValueError("Игрок с таким Free Fire ID не зарегистрирован.")
        row = self.get_week_player(week_start, player_id)
        old = int(row["activity"]) if row else 0
        return self.add_activity(week_start, week_end, player_id, new_activity - old)

    def _recalculate_week(self,week_start,cursor=None):
        c=cursor or self.conn.cursor(); row=c.execute("SELECT COALESCE(SUM(activity),0),COUNT(*) FROM week_players WHERE week_start=?",(week_start,)).fetchone(); c.execute("UPDATE weeks SET total_activity=?,players_count=?,updated_at=? WHERE week_start=?",(row[0],row[1],self._now(),week_start))
        if cursor is None:self.conn.commit()

    def mark_publish_requested(self, week_start):
        now = self._now()
        self.conn.execute("UPDATE weeks SET publish_requested_at=COALESCE(publish_requested_at,?),updated_at=? WHERE week_start=?", (now, now, week_start))
        self.conn.commit()

    def confirm_publish(self, week_start):
        now = self._now()
        self.conn.execute("UPDATE weeks SET publish_confirmed_at=COALESCE(publish_confirmed_at,?),updated_at=? WHERE week_start=?", (now, now, week_start))
        self.conn.commit()

    def claim_publish(self, week_start):
        now = self._now()
        cur = self.conn.execute("UPDATE weeks SET published=2,publish_started_at=?,updated_at=? WHERE week_start=? AND published=0 AND publish_confirmed_at IS NOT NULL", (now, now, week_start))
        self.conn.commit()
        return cur.rowcount == 1

    def release_publish_claim(self, week_start):
        self.conn.execute("UPDATE weeks SET published=0,publish_started_at=NULL,updated_at=? WHERE week_start=? AND published=2", (self._now(), week_start))
        self.conn.commit()

    def mark_published(self, week_start):
        self.conn.execute("UPDATE weeks SET published=1,published_at=COALESCE(published_at,?),updated_at=? WHERE week_start=? AND published IN (0,2)", (self._now(), self._now(), week_start))
        self.conn.commit()

    # ---------------- queries ----------------
    def get_week_players(self,week_start): return self.conn.execute("SELECT wp.*,p.telegram_username FROM week_players wp LEFT JOIN players p ON p.player_id=wp.player_id WHERE wp.week_start=? ORDER BY wp.activity DESC,wp.player_id",(week_start,)).fetchall()
    def get_week_player(self,week_start,player_id): return self.conn.execute("SELECT wp.*,p.telegram_username FROM week_players wp LEFT JOIN players p ON p.player_id=wp.player_id WHERE wp.week_start=? AND wp.player_id=?",(week_start,str(player_id))).fetchone()
    def get_week_player_position(self,week_start,player_id):
        rows=self.get_week_players(week_start)
        for i,r in enumerate(rows,1):
            if r["player_id"]==str(player_id): return i
        return None
    def get_low_activity_players(self,week_start,limit,threshold): return self.conn.execute("SELECT wp.player_id,wp.nick,wp.activity,p.telegram_username FROM week_players wp LEFT JOIN players p ON p.player_id=wp.player_id WHERE wp.week_start=? AND wp.activity<? ORDER BY wp.activity ASC LIMIT ?",(week_start,threshold,limit)).fetchall()
    def get_top_players(self, limit=20, week_start=None):
        if week_start:
            return self.conn.execute("SELECT wp.*,p.telegram_username,p.total_activity FROM week_players wp LEFT JOIN players p ON p.player_id=wp.player_id WHERE wp.week_start=? ORDER BY wp.activity DESC,wp.player_id LIMIT ?", (week_start, limit)).fetchall()
        return self.conn.execute("SELECT * FROM players ORDER BY total_activity DESC LIMIT ?", (limit,)).fetchall()
    def get_player_history(self,player_id,limit=5): return self.conn.execute("SELECT * FROM week_players WHERE player_id=? ORDER BY week_start DESC LIMIT ?",(str(player_id),limit)).fetchall()
    def get_all_time_total(self): return self.conn.execute("SELECT COALESCE(SUM(total_activity),0) FROM players").fetchone()[0]

    def set_total_activity(self, player_id: str, total_activity: int):
        """Set a player's lifetime activity without touching any weekly record."""
        player_id = str(player_id).strip()
        total_activity = int(total_activity)
        if total_activity < 0:
            raise ValueError("Общее количество очков не может быть отрицательным.")
        player = self.get_player(player_id)
        if not player:
            raise ValueError("Игрок не найден.")
        old_value = int(player["total_activity"] or 0)
        now = self._now()
        self.conn.execute(
            "UPDATE players SET total_activity=?, updated_at=? WHERE player_id=?",
            (total_activity, now, player_id),
        )
        self.conn.commit()
        return {
            "old_total": old_value,
            "new_total": total_activity,
            "delta": total_activity - old_value,
        }

    def adjust_total_activity(self, player_id: str, delta: int):
        """Adjust lifetime activity without touching any weekly record."""
        player_id = str(player_id).strip()
        player = self.get_player(player_id)
        if not player:
            raise ValueError("Игрок не найден.")
        old_value = int(player["total_activity"] or 0)
        new_value = old_value + int(delta)
        if new_value < 0:
            raise ValueError("Общее количество очков не может быть отрицательным.")
        return self.set_total_activity(player_id, new_value)

    def get_player_count_with_week(self, week_start):
        return self.conn.execute("SELECT COUNT(*) FROM week_players WHERE week_start=?", (week_start,)).fetchone()[0]

    def get_week_totals(self):
        return self.conn.execute("SELECT COALESCE(SUM(total_activity),0) AS lifetime_total, COUNT(*) AS players_count, COALESCE(SUM(CASE WHEN total_activity>0 THEN 1 ELSE 0 END),0) AS active_players FROM players").fetchone()

    # ---------------- rewards ----------------
    def calculate_rewards(self,week_start,threshold_low=5000,threshold_high=12000):
        rows=self.get_week_players(week_start); now=self._now(); c=self.conn.cursor()
        for r in rows:
            if r["activity"]>=threshold_high: typ,req="monthly",threshold_high
            elif r["activity"]>=threshold_low: typ,req="weekly",threshold_low
            else: continue
            c.execute("INSERT INTO rewards(week_start,player_id,reward_type,required_activity,actual_activity,status,created_at,updated_at) VALUES(?,?,?,?,?,'earned',?,?) ON CONFLICT(week_start,player_id) DO UPDATE SET reward_type=excluded.reward_type,required_activity=excluded.required_activity,actual_activity=excluded.actual_activity,updated_at=excluded.updated_at",(week_start,r["player_id"],typ,req,r["activity"],now,now))
        self.conn.commit()
        return self.get_rewards(week_start)
    def get_rewards(self,week_start,status=None):
        q="SELECT r.*,p.nick FROM rewards r LEFT JOIN players p ON p.player_id=r.player_id WHERE r.week_start=?"; args=[week_start]
        if status: q+=" AND r.status=?"; args.append(status)
        return self.conn.execute(q+" ORDER BY required_activity DESC,actual_activity DESC",args).fetchall()
    def mark_reward_awarded(self,reward_id,admin_id):
        self.conn.execute("UPDATE rewards SET status='awarded',awarded_at=?,awarded_by=?,updated_at=? WHERE reward_id=? AND status!='awarded'",(self._now(),admin_id,self._now(),reward_id)); self.conn.commit()
    def cancel_reward(self,reward_id): self.conn.execute("UPDATE rewards SET status='cancelled',updated_at=? WHERE reward_id=?",(self._now(),reward_id)); self.conn.commit()

    # ---------------- logs ----------------
    def log(self,action,actor_id=None,details=None):
        self.conn.execute("INSERT INTO logs(created_at,actor_id,action,details) VALUES(?,?,?,?)",(self._now(),actor_id,action,details)); self.conn.commit()
    def get_logs(self,limit=20,offset=0): return self.conn.execute("SELECT * FROM logs ORDER BY id DESC LIMIT ? OFFSET ?",(limit,offset)).fetchall()
    def clear_logs(self): self.conn.execute("DELETE FROM logs"); self.conn.commit()


    # ---------------- admin roles ----------------
    def get_admin_role(self, telegram_id):
        row=self.conn.execute("SELECT role_level FROM admin_roles WHERE telegram_id=?",(int(telegram_id),)).fetchone()
        return int(row[0]) if row else 1

    def set_admin_role(self, telegram_id, role_level):
        self.conn.execute("INSERT INTO admin_roles(telegram_id,role_level,updated_at) VALUES(?,?,?) ON CONFLICT(telegram_id) DO UPDATE SET role_level=excluded.role_level,updated_at=excluded.updated_at",(int(telegram_id),int(role_level),self._now())); self.conn.commit()

    def get_admin_roles(self):
        return self.conn.execute("SELECT * FROM admin_roles ORDER BY role_level DESC, telegram_id").fetchall()

    def get_player_by_telegram_username(self, username):
        username = str(username).lstrip("@")
        return self.conn.execute(
            "SELECT * FROM players WHERE lower(telegram_username)=lower(?) LIMIT 1",
            (username,)
        ).fetchone()

    # ---------------- referrals / coins ----------------
    def get_referral_pending(self, telegram_id):
        return self.conn.execute("SELECT * FROM referrals WHERE telegram_id=? AND status='pending'", (int(telegram_id),)).fetchone()

    def set_referral_pending(self, telegram_id, referrer_telegram_id, referrer_player_id=None):
        if int(telegram_id) == int(referrer_telegram_id):
            return False
        existing = self.conn.execute("SELECT * FROM referrals WHERE telegram_id=?", (int(telegram_id),)).fetchone()
        if existing:
            return False
        self.conn.execute("INSERT INTO referrals(telegram_id,referrer_telegram_id,referrer_player_id,status,created_at) VALUES(?,?,?,'pending',?)", (int(telegram_id), int(referrer_telegram_id), referrer_player_id, self._now()))
        self.conn.commit()
        return True

    def complete_referral(self, telegram_id):
        row = self.get_referral_pending(telegram_id)
        if not row:
            return None
        self.conn.execute("UPDATE referrals SET status='completed',completed_at=? WHERE telegram_id=? AND status='pending'", (self._now(), int(telegram_id)))
        self.conn.commit()
        return row

    def get_coin_balance(self, telegram_id):
        row = self.conn.execute("SELECT coins FROM coin_balances WHERE telegram_id=?", (int(telegram_id),)).fetchone()
        return int(row[0]) if row else 0

    def add_coins(self, telegram_id, amount, reason, meta=None):
        amount = int(amount)
        if amount == 0:
            return self.get_coin_balance(telegram_id)
        now = self._now()
        c = self.conn.cursor()
        try:
            c.execute("INSERT INTO coin_balances(telegram_id,coins,updated_at) VALUES(?,?,?) ON CONFLICT(telegram_id) DO UPDATE SET coins=coins+excluded.coins,updated_at=excluded.updated_at", (int(telegram_id), amount, now))
            balance = c.execute("SELECT coins FROM coin_balances WHERE telegram_id=?", (int(telegram_id),)).fetchone()[0]
            if balance < 0:
                raise ValueError("Недостаточно коинов.")
            c.execute("INSERT INTO coin_transactions(telegram_id,amount,reason,created_at,meta) VALUES(?,?,?,?,?)", (int(telegram_id), amount, reason, now, meta))
            self.conn.commit()
            return int(balance)
        except Exception:
            self.conn.rollback()
            raise

    def spend_coins(self, telegram_id, amount, reason, meta=None):
        amount = int(amount)
        if amount <= 0:
            raise ValueError("Сумма должна быть положительной.")
        balance = self.get_coin_balance(telegram_id)
        if balance < amount:
            raise ValueError(f"Недостаточно коинов: нужно {amount}, есть {balance}.")
        return self.add_coins(telegram_id, -amount, reason, meta)

    def get_coin_transactions(self, telegram_id, limit=10):
        return self.conn.execute("SELECT * FROM coin_transactions WHERE telegram_id=? ORDER BY id DESC LIMIT ?", (int(telegram_id), int(limit))).fetchall()

    # ---------------- shop requests ----------------
    def create_shop_request(self, telegram_id, request_type, coins_cost, reward_amount):
        cur=self.conn.execute("INSERT INTO shop_requests(telegram_id,request_type,coins_cost,reward_amount,status,created_at) VALUES(?,?,?,?,?,?)", (int(telegram_id),request_type,int(coins_cost),int(reward_amount),'pending',self._now()))
        self.conn.commit()
        return cur.lastrowid

    def get_shop_requests(self, status='pending', limit=50):
        return self.conn.execute("SELECT * FROM shop_requests WHERE status=? ORDER BY request_id DESC LIMIT ?", (status,int(limit))).fetchall()

    def get_shop_request(self, request_id):
        return self.conn.execute("SELECT * FROM shop_requests WHERE request_id=?", (int(request_id),)).fetchone()

    def handle_shop_request(self, request_id, admin_id, approve=True):
        row=self.get_shop_request(request_id)
        if not row or row['status']!='pending':
            raise ValueError('Заявка уже обработана или не найдена.')
        if approve:
            self.spend_coins(row['telegram_id'], row['coins_cost'], 'shop_exchange', json.dumps({'request_id':request_id,'type':row['request_type']},ensure_ascii=False))
            status='approved'
        else:
            status='declined'
        self.conn.execute("UPDATE shop_requests SET status=?,handled_at=?,handled_by=? WHERE request_id=? AND status='pending'", (status,self._now(),int(admin_id),int(request_id)))
        self.conn.commit()
        return status

    # ---------------- moderation ----------------
    def add_warning(self, chat_id, user_id, admin_id, reason, points=1):
        now = self._now()
        self.conn.execute("INSERT INTO moderation_warnings(chat_id,user_id,admin_id,reason,points,created_at) VALUES(?,?,?,?,?,?)", (int(chat_id),int(user_id),int(admin_id),reason,int(points),now))
        self.conn.commit()
        return self.get_warning_count(chat_id, user_id)

    def get_warning_count(self, chat_id, user_id):
        row = self.conn.execute("SELECT COALESCE(SUM(points),0) FROM moderation_warnings WHERE chat_id=? AND user_id=? AND active=1", (int(chat_id),int(user_id))).fetchone()
        return int(row[0])

    def get_warnings(self, chat_id, user_id, limit=10):
        return self.conn.execute("SELECT * FROM moderation_warnings WHERE chat_id=? AND user_id=? ORDER BY id DESC LIMIT ?", (int(chat_id),int(user_id),int(limit))).fetchall()

    def clear_warnings(self, chat_id, user_id):
        self.conn.execute("UPDATE moderation_warnings SET active=0 WHERE chat_id=? AND user_id=? AND active=1", (int(chat_id),int(user_id)))
        self.conn.commit()

    def set_ban(self, chat_id, user_id, admin_id, reason, banned_until=None):
        now = self._now()
        self.conn.execute("INSERT INTO moderation_bans(chat_id,user_id,admin_id,reason,banned_until,active,created_at) VALUES(?,?,?,?,?,1,?) ON CONFLICT(chat_id,user_id) DO UPDATE SET admin_id=excluded.admin_id,reason=excluded.reason,banned_until=excluded.banned_until,active=1,created_at=excluded.created_at", (int(chat_id),int(user_id),int(admin_id),reason,banned_until,now))
        self.conn.commit()

    def clear_ban(self, chat_id, user_id):
        self.conn.execute("UPDATE moderation_bans SET active=0 WHERE chat_id=? AND user_id=?", (int(chat_id),int(user_id)))
        self.conn.commit()

    def get_ban(self, chat_id, user_id):
        return self.conn.execute("SELECT * FROM moderation_bans WHERE chat_id=? AND user_id=? AND active=1", (int(chat_id),int(user_id))).fetchone()

    def get_referral_stats(self, telegram_id):
        row = self.conn.execute("SELECT COUNT(*) FROM referrals WHERE referrer_telegram_id=? AND status='completed'", (int(telegram_id),)).fetchone()
        return int(row[0])

    def close(self): self.conn.close()


    # --- V4 Groq AI usage ---
    def init_ai_usage_table(self):
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS ai_usage (
                    usage_date TEXT PRIMARY KEY,
                    key1_requests INTEGER NOT NULL DEFAULT 0,
                    key2_requests INTEGER NOT NULL DEFAULT 0,
                    key3_requests INTEGER NOT NULL DEFAULT 0,
                    ai_enabled INTEGER NOT NULL DEFAULT 1,
                    last_error TEXT,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)

    def get_ai_usage(self, usage_date):
        self.init_ai_usage_table()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM ai_usage WHERE usage_date = ?", (usage_date,)
            ).fetchone()
            if row:
                return dict(row)
            conn.execute(
                "INSERT INTO ai_usage(usage_date) VALUES (?)", (usage_date,)
            )
            row = conn.execute(
                "SELECT * FROM ai_usage WHERE usage_date = ?", (usage_date,)
            ).fetchone()
            return dict(row)

    def set_ai_usage(self, usage_date, key_index, count, ai_enabled=1, last_error=None):
        self.init_ai_usage_table()
        col = {1:"key1_requests", 2:"key2_requests", 3:"key3_requests"}[int(key_index)]
        with self._connect() as conn:
            conn.execute(
                f"UPDATE ai_usage SET {col}=?, ai_enabled=?, last_error=?, updated_at=CURRENT_TIMESTAMP WHERE usage_date=?",
                (int(count), int(ai_enabled), last_error, usage_date)
            )

    def set_ai_enabled(self, usage_date, enabled, last_error=None):
        self.init_ai_usage_table()
        with self._connect() as conn:
            conn.execute(
                "UPDATE ai_usage SET ai_enabled=?, last_error=?, updated_at=CURRENT_TIMESTAMP WHERE usage_date=?",
                (int(enabled), last_error, usage_date)
            )
