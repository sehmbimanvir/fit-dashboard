import os
import threading
import duckdb
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional

def parse_input_datetime(val: str) -> datetime:
    val = val.strip().strip("'\"")
    try:
        num = float(val)
        if num > 1000000000000:
            num /= 1000.0
        return datetime.fromtimestamp(num, timezone.utc)
    except ValueError:
        pass
    
    val_cleaned = val.replace(" ", "T")
    if val_cleaned.endswith("Z"):
        val_cleaned = val_cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(val_cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        pass

    try:
        from dateutil import parser
        dt = parser.parse(val)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass

    raise ValueError(f"Could not parse datetime string: {val}")


WAL_LIMIT_BYTES = 25 * 1024 * 1024

class Database:
    def __init__(self, db_path: str):
        self.db_path = db_path
        # Lazy open or open now
        # Standard: open duckdb connection now
        # We handle Broken WAL file quarantining before startup if any
        self.quarantine_broken_wal_if_needed()
        self.conn = duckdb.connect(db_path)
        self.lock = threading.Lock()
        self.init_schema()

    def quarantine_broken_wal_if_needed(self):
        # We check if DuckDB database fails to open due to WAL replay error.
        # This is handled here by attempting a lightweight test connection.
        wal_path = f"{self.db_path}.wal"
        if not os.path.exists(wal_path):
            return
        try:
            conn = duckdb.connect(self.db_path)
            conn.close()
        except Exception as e:
            err_msg = str(e).lower()
            if "failure while replaying wal file" in err_msg or "databasemanager::getdefaultdatabase" in err_msg:
                # quarantine WAL file
                import time
                ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
                quarantined_path = f"{self.db_path}.wal.broken.{ts}"
                try:
                    if os.path.exists(wal_path):
                        os.rename(wal_path, quarantined_path)
                        print(f"Broken WAL file detected and quarantined to {quarantined_path}")
                except Exception as rename_err:
                    print(f"Failed to quarantine broken WAL file: {rename_err}")

    def wal_path(self) -> str:
        return f"{self.db_path}.wal"

    def flush_wal_to_disk(self):
        with self.lock:
            self.conn.execute("CHECKPOINT")

    def checkpoint_if_wal_exceeds_limit(self) -> bool:
        path = self.wal_path()
        if not os.path.exists(path):
            return False
        try:
            wal_size = os.path.getsize(path)
            if wal_size > WAL_LIMIT_BYTES:
                self.flush_wal_to_disk()
                return True
        except Exception:
            pass
        return False

    def init_schema(self):
        with self.lock:
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id BIGINT PRIMARY KEY,
                    username VARCHAR NOT NULL UNIQUE,
                    password_hash VARCHAR NOT NULL,
                    created_at TIMESTAMP DEFAULT now()
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    token VARCHAR PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    created_at TIMESTAMP DEFAULT now(),
                    expires_at TIMESTAMP NOT NULL
                );

                CREATE TABLE IF NOT EXISTS activities (
                    id BIGINT PRIMARY KEY,
                    file_hash VARCHAR NOT NULL UNIQUE,
                    file_name VARCHAR NOT NULL,
                    activity_name VARCHAR NOT NULL,
                    sport VARCHAR,
                    device VARCHAR,
                    start_ts_utc TIMESTAMP,
                    end_ts_utc TIMESTAMP,
                    duration_s REAL,
                    distance_m REAL,
                    start_latitude DOUBLE,
                    start_longitude DOUBLE,
                    source VARCHAR,
                    imported_at TIMESTAMP DEFAULT now(),
                    metadata_json VARCHAR
                );

                CREATE TABLE IF NOT EXISTS records (
                    activity_id BIGINT NOT NULL,
                    timestamp_ms BIGINT NOT NULL,
                    latitude DOUBLE,
                    longitude DOUBLE,
                    altitude_m REAL,
                    distance_m REAL,
                    speed_m_s REAL,
                    cadence BIGINT,
                    heart_rate BIGINT,
                    power BIGINT,
                    temperature_c REAL,
                    raw_fields_json VARCHAR
                );

                DROP INDEX IF EXISTS idx_records_activity_time;
                DROP INDEX IF EXISTS idx_activities_start_time;

                CREATE TABLE IF NOT EXISTS settings (
                    key VARCHAR PRIMARY KEY,
                    value VARCHAR NOT NULL
                );

                CREATE TABLE IF NOT EXISTS file_hash_blacklist (
                    file_hash VARCHAR PRIMARY KEY,
                    created_at TIMESTAMP DEFAULT now()
                );
            """)

            # Add missing columns
            try:
                self.conn.execute("ALTER TABLE activities ADD COLUMN IF NOT EXISTS start_latitude DOUBLE")
            except Exception:
                pass
            try:
                self.conn.execute("ALTER TABLE activities ADD COLUMN IF NOT EXISTS start_longitude DOUBLE")
            except Exception:
                pass

            # Type migrations
            self.migrate_numeric_types_if_needed()

            # Fill missing start coords
            self.conn.execute("""
                UPDATE activities
                SET
                    start_latitude = (
                        SELECT CAST(r.latitude AS DOUBLE)
                        FROM records r
                        WHERE r.activity_id = activities.id
                            AND r.latitude IS NOT NULL
                            AND r.longitude IS NOT NULL
                        ORDER BY r.timestamp_ms ASC
                        LIMIT 1
                    ),
                    start_longitude = (
                        SELECT CAST(r.longitude AS DOUBLE)
                        FROM records r
                        WHERE r.activity_id = activities.id
                            AND r.latitude IS NOT NULL
                            AND r.longitude IS NOT NULL
                        ORDER BY r.timestamp_ms ASC
                        LIMIT 1
                    )
                WHERE start_latitude IS NULL OR start_longitude IS NULL
            """)

    def column_type_matches(self, table: str, column: str, expected: str) -> bool:
        try:
            res = self.conn.execute(f"PRAGMA table_info('{table}')").fetchall()
            for r in res:
                col_name = r[1]
                col_type = r[2]
                if col_name == column:
                    actual_type = col_type.strip().upper()
                    exp_type = expected.strip().upper()
                    if exp_type == "REAL":
                        return actual_type in ("REAL", "FLOAT", "FLOAT4")
                    elif exp_type == "DOUBLE":
                        return actual_type in ("DOUBLE", "FLOAT8")
                    return actual_type == exp_type
        except Exception:
            pass
        return False

    def migrate_numeric_types_if_needed(self):
        # We check if columns mismatch
        act_needs = not self.column_type_matches("activities", "duration_s", "REAL") or \
                    not self.column_type_matches("activities", "distance_m", "REAL")
        if act_needs:
            print("migrating activities numeric columns")
            self.conn.execute("""
                CREATE TABLE activities_migrated (
                    id BIGINT PRIMARY KEY,
                    file_hash VARCHAR NOT NULL UNIQUE,
                    file_name VARCHAR NOT NULL,
                    activity_name VARCHAR NOT NULL,
                    sport VARCHAR,
                    device VARCHAR,
                    start_ts_utc TIMESTAMP,
                    end_ts_utc TIMESTAMP,
                    duration_s REAL,
                    distance_m REAL,
                    source VARCHAR,
                    imported_at TIMESTAMP DEFAULT now(),
                    metadata_json VARCHAR
                );

                INSERT INTO activities_migrated (
                    id, file_hash, file_name, activity_name, sport, device,
                    start_ts_utc, end_ts_utc, duration_s, distance_m, source,
                    imported_at, metadata_json
                )
                SELECT
                    id, file_hash, file_name, activity_name, sport, device,
                    start_ts_utc, end_ts_utc,
                    CAST(duration_s AS REAL),
                    CAST(distance_m AS REAL),
                    source,
                    imported_at,
                    metadata_json
                FROM activities;

                DROP TABLE activities;
                ALTER TABLE activities_migrated RENAME TO activities;
            """)

        rec_needs = not self.column_type_matches("records", "latitude", "DOUBLE") or \
                    not self.column_type_matches("records", "longitude", "DOUBLE") or \
                    not self.column_type_matches("records", "altitude_m", "REAL") or \
                    not self.column_type_matches("records", "distance_m", "REAL") or \
                    not self.column_type_matches("records", "speed_m_s", "REAL") or \
                    not self.column_type_matches("records", "temperature_c", "REAL")
        if rec_needs:
            print("migrating records numeric columns")
            self.conn.execute("""
                CREATE TABLE records_migrated (
                    activity_id BIGINT NOT NULL,
                    timestamp_ms BIGINT NOT NULL,
                    latitude DOUBLE,
                    longitude DOUBLE,
                    altitude_m REAL,
                    distance_m REAL,
                    speed_m_s REAL,
                    cadence BIGINT,
                    heart_rate BIGINT,
                    power BIGINT,
                    temperature_c REAL,
                    raw_fields_json VARCHAR
                );

                INSERT INTO records_migrated (
                    activity_id, timestamp_ms, latitude, longitude, altitude_m,
                    distance_m, speed_m_s, cadence, heart_rate, power,
                    temperature_c, raw_fields_json
                )
                SELECT
                    activity_id, timestamp_ms,
                    CAST(latitude AS DOUBLE),
                    CAST(longitude AS DOUBLE),
                    CAST(altitude_m AS REAL),
                    CAST(distance_m AS REAL),
                    CAST(speed_m_s AS REAL),
                    cadence, heart_rate, power,
                    CAST(temperature_c AS REAL),
                    raw_fields_json
                FROM records;

                DROP TABLE records;
                ALTER TABLE records_migrated RENAME TO records;
            """)

            # Drop index if it exists to prevent delete errors
            self.conn.execute("DROP INDEX IF EXISTS idx_records_activity_time")

    def has_user(self) -> bool:
        with self.lock:
            r = self.conn.execute("SELECT COUNT(*) FROM users").fetchone()
            return r[0] > 0

    def create_user(self, username: str, password_hash: str):
        with self.lock:
            self.conn.execute(
                "INSERT INTO users (id, username, password_hash) VALUES (1, ?, ?)",
                [username, password_hash]
            )
        self.checkpoint_if_wal_exceeds_limit()

    def get_password_hash(self) -> Optional[str]:
        with self.lock:
            r = self.conn.execute("SELECT password_hash FROM users LIMIT 1").fetchone()
            return r[0] if r else None

    def insert_session(self, token: str, expiry_iso: str):
        with self.lock:
            self.conn.execute(
                "INSERT INTO sessions (token, user_id, expires_at) VALUES (?, 1, ?)",
                [token, expiry_iso]
            )
        self.checkpoint_if_wal_exceeds_limit()

    def delete_sessions_for_user(self, user_id: int):
        with self.lock:
            self.conn.execute("DELETE FROM sessions WHERE user_id = ?", [user_id])
        self.checkpoint_if_wal_exceeds_limit()

    def purge_expired_sessions(self) -> int:
        with self.lock:
            # DuckDB supports now()
            cnt = self.conn.execute("SELECT COUNT(*) FROM sessions WHERE expires_at <= now()").fetchone()[0]
            if cnt > 0:
                self.conn.execute("DELETE FROM sessions WHERE expires_at <= now()")
            return cnt

    def session_valid(self, token: str) -> bool:
        with self.lock:
            r = self.conn.execute("SELECT COUNT(*) FROM sessions WHERE token = ? AND expires_at > now()", [token]).fetchone()
            return r[0] > 0

    def delete_session(self, token: str):
        with self.lock:
            self.conn.execute("DELETE FROM sessions WHERE token = ?", [token])

    def is_file_imported(self, file_hash: str) -> bool:
        with self.lock:
            r = self.conn.execute("SELECT COUNT(*) FROM activities WHERE file_hash = ?", [file_hash]).fetchone()
            return r[0] > 0

    def activity_exists_with_exact_times(self, start_ts_utc: str, end_ts_utc: str) -> bool:
        with self.lock:
            # Cast timestamp strings to match TIMESTAMP format
            r = self.conn.execute(
                "SELECT COUNT(*) FROM activities WHERE start_ts_utc = CAST(? AS TIMESTAMP) AND end_ts_utc = CAST(? AS TIMESTAMP)",
                [start_ts_utc, end_ts_utc]
            ).fetchone()
            return r[0] > 0

    def insert_activity(self, p: Dict[str, Any]) -> int:
        def round_6_to_f32(val):
            if val is None:
                return None
            return round(float(val), 6)

        with self.lock:
            res = self.conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM activities").fetchone()
            activity_id = res[0]

            self.conn.execute("""
                INSERT INTO activities (id, file_hash, file_name, activity_name, sport, device, start_ts_utc, end_ts_utc, duration_s, distance_m, start_latitude, start_longitude, source, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, [
                activity_id,
                p["file_hash"],
                p["file_name"],
                p["activity_name"],
                p["sport"],
                p["device"],
                p["start_ts_utc"],
                p["end_ts_utc"],
                round_6_to_f32(p["duration_s"]),
                round_6_to_f32(p["distance_m"]),
                p["start_latitude"],
                p["start_longitude"],
                p["source_format"],
                p["metadata_json"]
            ])

            # Bulk records insert
            import json
            records_data = []
            for r in p["records"]:
                records_data.append((
                    activity_id,
                    r["timestamp_ms"],
                    r.get("latitude"),
                    r.get("longitude"),
                    round_6_to_f32(r.get("altitude_m")) if r.get("altitude_m") is not None else None,
                    round_6_to_f32(r.get("distance_m")) if r.get("distance_m") is not None else None,
                    round_6_to_f32(r.get("speed_m_s")) if r.get("speed_m_s") is not None else None,
                    r.get("cadence"),
                    r.get("heart_rate"),
                    r.get("power"),
                    round_6_to_f32(r.get("temperature_c")) if r.get("temperature_c") is not None else None,
                    json.dumps(r.get("raw_fields", {}))
                ))

            self.conn.executemany("""
                INSERT INTO records (activity_id, timestamp_ms, latitude, longitude, altitude_m, distance_m, speed_m_s, cadence, heart_rate, power, temperature_c, raw_fields_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, records_data)

        self.checkpoint_if_wal_exceeds_limit()
        return activity_id

    def list_activities(self) -> List[Dict[str, Any]]:
        with self.lock:
            rows = self.conn.execute("""
                SELECT id, file_name, activity_name, COALESCE(sport,''), COALESCE(device,''), 
                       CAST(start_ts_utc AS VARCHAR), CAST(end_ts_utc AS VARCHAR), 
                       CAST(COALESCE(duration_s,0) AS DOUBLE), CAST(COALESCE(distance_m,0) AS DOUBLE), 
                       CAST(start_latitude AS DOUBLE), CAST(start_longitude AS DOUBLE), COALESCE(metadata_json,'')
                FROM activities ORDER BY start_ts_utc DESC
            """).fetchall()
            
            out = []
            for r in rows:
                out.append({
                    "id": r[0],
                    "file_name": r[1],
                    "activity_name": r[2],
                    "sport": r[3],
                    "device": r[4],
                    "start_ts_utc": r[5],
                    "end_ts_utc": r[6],
                    "duration_s": r[7],
                    "distance_m": r[8],
                    "start_latitude": r[9],
                    "start_longitude": r[10],
                    "metadata_json": r[11]
                })
            return out

    def rename_activity(self, activity_id: int, name: str) -> bool:
        with self.lock:
            exists = self.conn.execute("SELECT COUNT(*) FROM activities WHERE id = ?", [activity_id]).fetchone()[0] > 0
            if not exists:
                return False
            self.conn.execute("UPDATE activities SET activity_name = ? WHERE id = ?", [name, activity_id])
        self.checkpoint_if_wal_exceeds_limit()
        return True

    def delete_activity(self, activity_id: int) -> bool:
        with self.lock:
            exists = self.conn.execute("SELECT COUNT(*) FROM activities WHERE id = ?", [activity_id]).fetchone()[0] > 0
            if not exists:
                return False
            self.conn.execute("DELETE FROM records WHERE activity_id = ?", [activity_id])
            self.conn.execute("DELETE FROM activities WHERE id = ?", [activity_id])
        self.checkpoint_if_wal_exceeds_limit()
        return True

    def get_activity_hash(self, activity_id: int) -> Optional[str]:
        with self.lock:
            r = self.conn.execute("SELECT file_hash FROM activities WHERE id = ?", [activity_id]).fetchone()
            return r[0] if r else None

    def overview(self) -> Dict[str, Any]:
        with self.lock:
            r = self.conn.execute("SELECT COUNT(*), CAST(COALESCE(SUM(distance_m),0) AS DOUBLE), CAST(COALESCE(SUM(duration_s),0) AS DOUBLE) FROM activities").fetchone()
            return {
                "activity_count": r[0] if r else 0,
                "total_distance_m": r[1] if r else 0.0,
                "total_duration_s": r[2] if r else 0.0
            }

    def get_lifetime_running_stats(self) -> Dict[str, Any]:
        import json
        with self.lock:
            rows = self.conn.execute("""
                SELECT 
                    CAST(COALESCE(distance_m, 0) AS DOUBLE), 
                    CAST(COALESCE(duration_s, 0) AS DOUBLE),
                    metadata_json
                FROM activities 
                WHERE LOWER(sport) = 'running'
            """).fetchall()
            
            count = len(rows)
            total_dist = 0.0
            total_dur = 0.0
            max_dist = 0.0
            
            total_hr_weighted = 0.0
            total_hr_weight = 0.0
            total_calories = 0
            
            for dist, dur, meta_str in rows:
                dist_m = float(dist or 0.0)
                dur_s = float(dur or 0.0)
                
                total_dist += dist_m
                total_dur += dur_s
                if dist_m > max_dist:
                    max_dist = dist_m
                
                if meta_str:
                    try:
                        meta = json.loads(meta_str)
                        session = meta.get("session", {})
                        avg_hr = session.get("avg_heart_rate")
                        calories = session.get("total_calories")
                        
                        if avg_hr is not None:
                            weight = dur_s if dur_s > 0 else 1.0
                            total_hr_weighted += float(avg_hr) * weight
                            total_hr_weight += weight
                            
                        if calories is not None:
                            total_calories += int(calories)
                    except Exception:
                        pass
            
            avg_dist = total_dist / count if count > 0 else 0.0
            avg_dur = total_dur / count if count > 0 else 0.0
            avg_hr_value = round(total_hr_weighted / total_hr_weight, 1) if total_hr_weight > 0 else None
            
            return {
                "count": count,
                "total_distance_m": total_dist,
                "total_duration_s": total_dur,
                "max_distance_m": max_dist,
                "avg_distance_m": avg_dist,
                "avg_duration_s": avg_dur,
                "avg_heart_rate": avg_hr_value,
                "total_calories": total_calories
            }

    def records_downsampled(self, activity_id: int, resolution_ms: int) -> List[Dict[str, Any]]:
        with self.lock:
            res_val = max(1000, resolution_ms)
            query = """
                SELECT
                    MIN(timestamp_ms) AS timestamp_ms,
                    CAST(AVG(latitude) AS DOUBLE) AS latitude,
                    CAST(AVG(longitude) AS DOUBLE) AS longitude,
                    CAST(AVG(altitude_m) AS DOUBLE) AS altitude_m,
                    CAST(MAX(distance_m) AS DOUBLE) AS distance_m,
                    CAST(AVG(speed_m_s) AS DOUBLE) AS speed_m_s,
                    AVG(cadence) AS cadence,
                    AVG(heart_rate) AS heart_rate,
                    AVG(power) AS power,
                    CAST(AVG(temperature_c) AS DOUBLE) AS temperature_c
                FROM records
                WHERE activity_id = ?
                GROUP BY (timestamp_ms / ?)
                ORDER BY timestamp_ms
            """
            rows = self.conn.execute(query, [activity_id, res_val]).fetchall()
            out = []
            for r in rows:
                out.append({
                    "timestamp_ms": r[0],
                    "latitude": r[1],
                    "longitude": r[2],
                    "altitude_m": r[3],
                    "distance_m": r[4],
                    "speed_m_s": r[5],
                    "cadence": int(r[6]) if r[6] is not None else None,
                    "heart_rate": int(r[7]) if r[7] is not None else None,
                    "power": int(r[8]) if r[8] is not None else None,
                    "temperature_c": r[9]
                })
            return out

    def add_blacklisted_hash(self, file_hash: str):
        with self.lock:
            self.conn.execute("DELETE FROM file_hash_blacklist WHERE file_hash = ?", [file_hash])
            self.conn.execute("INSERT INTO file_hash_blacklist (file_hash) VALUES (?)", [file_hash])
        self.checkpoint_if_wal_exceeds_limit()

    def remove_blacklisted_hash(self, file_hash: str):
        with self.lock:
            self.conn.execute("DELETE FROM file_hash_blacklist WHERE file_hash = ?", [file_hash])
        self.checkpoint_if_wal_exceeds_limit()

    def is_hash_blacklisted(self, file_hash: str) -> bool:
        with self.lock:
            r = self.conn.execute("SELECT COUNT(*) FROM file_hash_blacklist WHERE file_hash = ?", [file_hash]).fetchone()
            return r[0] > 0

    def clear_blacklisted_hashes(self) -> int:
        with self.lock:
            cnt = self.conn.execute("SELECT COUNT(*) FROM file_hash_blacklist").fetchone()[0]
            self.conn.execute("DELETE FROM file_hash_blacklist")
        self.checkpoint_if_wal_exceeds_limit()
        return cnt

    def blacklisted_hash_count(self) -> int:
        with self.lock:
            r = self.conn.execute("SELECT COUNT(*) FROM file_hash_blacklist").fetchone()
            return r[0] if r else 0

    def get_setting(self, key: str) -> Optional[str]:
        with self.lock:
            r = self.conn.execute("SELECT value FROM settings WHERE key = ?", [key]).fetchone()
            return r[0] if r else None

    def set_setting(self, key: str, value: str):
        with self.lock:
            self.conn.execute("DELETE FROM settings WHERE key = ?", [key])
            self.conn.execute("INSERT INTO settings (key, value) VALUES (?, ?)", [key, value])
        self.checkpoint_if_wal_exceeds_limit()

    def delete_setting(self, key: str):
        with self.lock:
            self.conn.execute("DELETE FROM settings WHERE key = ?", [key])
        self.checkpoint_if_wal_exceeds_limit()

    def check_activity_exists_by_minute(self, start_time_str: str) -> bool:
        dt = parse_input_datetime(start_time_str)
        dt_minute_str = dt.strftime("%Y-%m-%d %H:%M:00")
        with self.lock:
            r = self.conn.execute("""
                SELECT COUNT(*) 
                FROM activities 
                WHERE date_trunc('minute', start_ts_utc) = CAST(? AS TIMESTAMP)
            """, [dt_minute_str]).fetchone()
            return r[0] > 0 if r else False
