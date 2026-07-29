import io
import math
import hashlib
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional, Tuple
import fitparse
import reverse_geocoder as rg

class NonActivityFitError(Exception):
    pass

def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def to_degrees_if_semicircles(v: Optional[float]) -> Optional[float]:
    if v is None:
        return None
    # Semicircles to degrees conversion
    if abs(v) > 180.0:
        return v * (180.0 / (2**31))
    return v

def make_val_serializable(val):
    if isinstance(val, datetime):
        return val.isoformat()
    if isinstance(val, bytes):
        try:
            return val.decode('utf-8', errors='ignore')
        except Exception:
            return val.hex()
    if isinstance(val, (list, tuple)):
        return [make_val_serializable(x) for x in val]
    if isinstance(val, dict):
        return {k: make_val_serializable(v) for k, v in val.items()}
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return None
    return val

def parse_timestamp_ms(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    raw = str(raw).strip()
    if raw.endswith('Z'):
        raw = raw[:-1] + '+00:00'
    raw = raw.replace(' ', 'T')
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    except Exception:
        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
            try:
                dt = datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc)
                return int(dt.timestamp() * 1000)
            except Exception:
                continue
    return None

def strip_known_extension(file_name: str) -> str:
    lower = file_name.lower()
    if lower.endswith(".fit") or lower.endswith(".tcx") or lower.endswith(".gpx"):
        cut = file_name.rfind('.')
        if cut != -1:
            return file_name[:cut]
    return file_name

def title_case_sport(sport: Any) -> str:
    if sport is None:
        return "Activity"
    sport = str(sport).strip()
    if not sport:
        return "Activity"
    return sport[0].upper() + sport[1:].lower()

def combine_device_name(
    product_name: Any,
    manufacturer: Any,
    product: Any
) -> Optional[str]:
    product_name = str(product_name or "").strip()
    if product_name:
        return product_name

    manufacturer = str(manufacturer or "").strip()
    product = str(product or "").strip()
    
    if product:
        lower = product.lower()
        is_numeric = product.isdigit()
        is_unknown = lower.startswith("unknown_variant_")
        if is_numeric or is_unknown:
            product = ""

    if manufacturer and product:
        return f"{manufacturer} {product}"
    elif manufacturer:
        return manufacturer
    elif product:
        return product
    return None

def build_activity_name(file_name: str, sport: str, points: List[Dict[str, Any]]) -> str:
    fallback = strip_known_extension(file_name)
    sport_label = title_case_sport(sport)

    # Find first point with valid lat/lon
    first_point = None
    for p in points:
        if p.get("latitude") is not None and p.get("longitude") is not None:
            first_point = p
            break

    if first_point:
        try:
            lat = first_point["latitude"]
            lon = first_point["longitude"]
            # reverse_geocoder search
            results = rg.search([(lat, lon)])
            if results:
                record = results[0]
                name = record.get("name", "").strip()
                admin1 = record.get("admin1", "").strip()
                loc_parts = []
                if name:
                    loc_parts.append(name)
                if admin1:
                    loc_parts.append(admin1)
                loc = ", ".join(loc_parts)
                if loc:
                    return f"{loc} — {sport_label}"
        except Exception:
            pass

    return fallback

def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    to_rad = math.pi / 180.0
    dlat = (lat2 - lat1) * to_rad
    dlon = (lon2 - lon1) * to_rad
    lat1r = lat1 * to_rad
    lat2r = lat2 * to_rad
    a = math.sin(dlat / 2.0)**2 + math.cos(lat1r) * math.cos(lat2r) * math.sin(dlon / 2.0)**2
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return r * c

def derive_distance_if_missing(points: List[Dict[str, Any]]):
    has_distance = any(p.get("distance_m") is not None for p in points)
    if has_distance:
        return

    cumulative = 0.0
    for i in range(len(points)):
        if i > 0:
            p_prev = points[i - 1]
            p_curr = points[i]
            if (
                p_prev.get("latitude") is not None and p_prev.get("longitude") is not None
                and p_curr.get("latitude") is not None and p_curr.get("longitude") is not None
            ):
                cumulative += haversine_m(
                    p_prev["latitude"], p_prev["longitude"],
                    p_curr["latitude"], p_curr["longitude"]
                )
        points[i]["distance_m"] = cumulative

def derive_speed_if_missing(points: List[Dict[str, Any]]):
    for i in range(1, len(points)):
        p_prev = points[i - 1]
        p_curr = points[i]
        if p_curr.get("speed_m_s") is not None:
            continue
        dt_s = (p_curr["timestamp_ms"] - p_prev["timestamp_ms"]) / 1000.0
        dd_m = 0.0
        if p_curr.get("distance_m") is not None and p_prev.get("distance_m") is not None:
            dd_m = p_curr["distance_m"] - p_prev["distance_m"]
        if dt_s > 0.0 and dd_m >= 0.0:
            p_curr["speed_m_s"] = dd_m / dt_s

def total_distance_m(points: List[Dict[str, Any]]) -> float:
    distances = [p["distance_m"] for p in points if p.get("distance_m") is not None]
    return max(distances) if distances else 0.0

def first_valid_coordinates(points: List[Dict[str, Any]]) -> Tuple[Optional[float], Optional[float]]:
    for p in points:
        if p.get("latitude") is not None and p.get("longitude") is not None:
            return p["latitude"], p["longitude"]
    return None, None

def parse_activity_bytes(file_name: str, data: bytes) -> Dict[str, Any]:
    ext = file_name.split('.')[-1].lower() if '.' in file_name else ""
    if ext == "fit":
        return parse_fit_bytes(file_name, data)
    elif ext == "tcx":
        return parse_tcx_bytes(file_name, data)
    elif ext == "gpx":
        return parse_gpx_bytes(file_name, data)
    else:
        # Check text signatures
        try:
            text = data.decode("utf-8", errors="ignore")
            if "<TrainingCenterDatabase" in text:
                return parse_tcx_bytes(file_name, data)
            elif "<gpx" in text:
                return parse_gpx_bytes(file_name, data)
        except Exception:
            pass
        raise ValueError("unsupported file extension; expected .fit, .tcx, or .gpx")

def parse_fit_bytes(file_name: str, data: bytes) -> Dict[str, Any]:
    file_hash = sha256_hex(data)
    
    try:
        fitfile = fitparse.FitFile(io.BytesIO(data))
    except Exception as e:
        raise ValueError(f"failed to parse FIT: {e}")

    points: List[Dict[str, Any]] = []
    sport = "unknown"
    sub_sport: Optional[str] = None
    device = ""
    
    file_id_product_name: Optional[str] = None
    file_id_manufacturer: Optional[str] = None
    file_id_product: Optional[str] = None
    file_id_serial_number: Optional[int] = None
    file_id_type_name: Optional[str] = None
    file_id_type_code: Optional[int] = None
    
    device_info_fallback_name: Optional[str] = None
    device_info_fallback_serial: Optional[int] = None
    device_info_creator_name: Optional[str] = None
    device_info_creator_serial: Optional[int] = None
    vo2_max: Optional[float] = None

    session_beginning_body_battery: Optional[int] = None
    session_ending_body_battery: Optional[int] = None
    session_max_heart_rate: Optional[int] = None
    session_avg_heart_rate: Optional[int] = None
    session_max_cadence: Optional[int] = None
    session_avg_cadence: Optional[int] = None
    session_total_elapsed_time_s: Optional[float] = None
    session_total_distance_m: Optional[float] = None
    session_total_calories: Optional[int] = None
    session_total_ascent_m: Optional[float] = None
    session_total_descent_m: Optional[float] = None
    session_avg_speed_m_s: Optional[float] = None
    session_max_speed_m_s: Optional[float] = None
    session_aerobic_training_effect: Optional[float] = None
    session_anaerobic_training_effect: Optional[float] = None
    session_recovery_time_hours: Optional[int] = None
    session_avg_power_watts: Optional[int] = None
    session_max_power_watts: Optional[int] = None
    session_avg_temp_c: Optional[float] = None
    lap_ranges: List[Dict[str, Any]] = []
    heart_rate_zone_bounds_bpm: List[int] = []
    hr_zone_times: Optional[Dict[str, Any]] = None

    min_ts: Optional[int] = None
    max_ts: Optional[int] = None

    for message in fitfile.messages:
        # Message type mapping
        if message.name == "record":
            vals = message.get_values()
            ts_val = vals.get("timestamp")
            if ts_val is None:
                continue
            
            # timestamp is typically datetime
            if isinstance(ts_val, datetime):
                ts = int(ts_val.replace(tzinfo=timezone.utc).timestamp() * 1000)
            else:
                ts = parse_timestamp_ms(str(ts_val))
            
            if ts is None:
                continue

            lat = to_degrees_if_semicircles(vals.get("position_lat"))
            lon = to_degrees_if_semicircles(vals.get("position_long"))
            
            alt = vals.get("enhanced_altitude")
            if alt is None:
                alt = vals.get("altitude")
                
            dist = vals.get("distance")
            
            speed = vals.get("enhanced_speed")
            if speed is None:
                speed = vals.get("speed")
                
            cadence = vals.get("cadence")
            hr = vals.get("heart_rate")
            power = vals.get("power")
            temp = vals.get("temperature")

            min_ts = ts if min_ts is None else min(min_ts, ts)
            max_ts = ts if max_ts is None else max(max_ts, ts)
            
            standard_keys = {
                "timestamp", "position_lat", "position_long", 
                "enhanced_altitude", "altitude", "distance", 
                "enhanced_speed", "speed", "cadence", "heart_rate", 
                "power", "temperature"
            }
            raw_fields = {}
            for k, v in vals.items():
                if k not in standard_keys and v is not None:
                    raw_fields[k] = make_val_serializable(v)

            points.append({
                "timestamp_ms": ts,
                "latitude": lat,
                "longitude": lon,
                "altitude_m": float(alt) if alt is not None else None,
                "distance_m": float(dist) if dist is not None else None,
                "speed_m_s": float(speed) if speed is not None else None,
                "cadence": int(cadence) if cadence is not None else None,
                "heart_rate": int(hr) if hr is not None else None,
                "power": int(power) if power is not None else None,
                "temperature_c": float(temp) if temp is not None else None,
                "raw_fields": raw_fields
            })
            
        elif message.name == "session":
            vals = message.get_values()
            if vals.get("sport"):
                sport = str(vals["sport"]).lower()
            if vals.get("sub_sport"):
                sub_sport = str(vals["sub_sport"]).lower()
            
            session_beginning_body_battery = vals.get("beginning_body_battery") or vals.get("start_body_battery")
            session_ending_body_battery = vals.get("ending_body_battery") or vals.get("end_body_battery")
            
            session_max_heart_rate = vals.get("max_heart_rate")
            session_avg_heart_rate = vals.get("avg_heart_rate")
            session_max_cadence = vals.get("max_cadence")
            session_avg_cadence = vals.get("avg_cadence")
            session_total_elapsed_time_s = vals.get("total_elapsed_time")
            session_total_distance_m = vals.get("total_distance")
            session_total_calories = vals.get("total_calories")

            session_total_ascent_m = vals.get("total_ascent")
            session_total_descent_m = vals.get("total_descent")
            session_avg_speed_m_s = vals.get("enhanced_avg_speed") or vals.get("avg_speed")
            session_max_speed_m_s = vals.get("enhanced_max_speed") or vals.get("max_speed")
            
            aerobic_te = vals.get("training_effect") or vals.get("aerobic_training_effect")
            if aerobic_te is not None:
                try:
                    val_te = float(aerobic_te)
                    if val_te > 10.0:
                        aerobic_te = val_te / 10.0
                    else:
                        aerobic_te = val_te
                except Exception:
                    pass
            session_aerobic_training_effect = aerobic_te

            anaerobic_te = vals.get("anaerobic_training_effect")
            if anaerobic_te is None and vals.get("unknown_193") is not None:
                try:
                    val_193 = float(vals["unknown_193"])
                    if val_193 > 10.0:
                        anaerobic_te = val_193 / 10.0
                    else:
                        anaerobic_te = val_193
                except Exception:
                    pass
            session_anaerobic_training_effect = anaerobic_te

            session_recovery_time_hours = vals.get("recovery_time")
            session_avg_power_watts = vals.get("avg_power")
            session_max_power_watts = vals.get("max_power")
            session_avg_temp_c = vals.get("avg_temperature")
            
        elif message.name == "device_info":
            vals = message.get_values()
            is_creator = False
            device_index = vals.get("device_index")
            if device_index == "creator" or device_index == 0:
                is_creator = True
                
            prod_name = vals.get("product_name")
            mfg = vals.get("manufacturer")
            prod = vals.get("garmin_product") or vals.get("product") or vals.get("favero_product")
            serial = vals.get("serial_number")
            if serial is not None:
                try:
                    serial = int(serial)
                    if serial <= 0:
                        serial = None
                except Exception:
                    serial = None
            
            cand_name = combine_device_name(prod_name, mfg, prod)
            
            if device_info_fallback_name is None:
                device_info_fallback_name = cand_name
            if device_info_fallback_serial is None:
                device_info_fallback_serial = serial
                
            if is_creator:
                device_info_creator_name = cand_name
                device_info_creator_serial = serial
                
        elif message.name == "file_id":
            vals = message.get_values()
            file_id_type_name = vals.get("type")
            if file_id_type_name is not None:
                file_id_type_name = str(file_id_type_name).strip()
            
            file_id_product_name = vals.get("product_name")
            file_id_manufacturer = vals.get("manufacturer")
            file_id_product = vals.get("garmin_product") or vals.get("product") or vals.get("favero_product")
            
            serial = vals.get("serial_number")
            if serial is not None:
                try:
                    serial = int(serial)
                    if serial <= 0:
                        serial = None
                except Exception:
                    serial = None
            file_id_serial_number = serial

        elif message.mesg_num == 140:
            for field in message.fields:
                if field.name == "unknown_field_7" or field.name == "unknown_7" or field.field_num == 7:
                    if field.value is not None:
                        try:
                            vo2_max = float(field.value) * 3.5 / 65536.0
                        except Exception:
                            pass

        elif message.name == "lap":
            vals = message.get_values()
            
            lap_start_ms = None
            lap_start_val = vals.get("start_time")
            if isinstance(lap_start_val, datetime):
                lap_start_ms = int(lap_start_val.replace(tzinfo=timezone.utc).timestamp() * 1000)
            elif lap_start_val is not None:
                lap_start_ms = parse_timestamp_ms(str(lap_start_val))
                
            lap_end_ms = None
            lap_end_val = vals.get("timestamp")
            if isinstance(lap_end_val, datetime):
                lap_end_ms = int(lap_end_val.replace(tzinfo=timezone.utc).timestamp() * 1000)
            elif lap_end_val is not None:
                lap_end_ms = parse_timestamp_ms(str(lap_end_val))

            standard_lap_keys = {
                "start_time", "timestamp", "total_elapsed_time", "total_timer_time", 
                "total_distance", "enhanced_avg_speed", "avg_speed", "enhanced_max_speed", 
                "max_speed", "avg_heart_rate", "max_heart_rate", "total_ascent", 
                "total_descent", "avg_cadence", "max_cadence", "total_calories", 
                "enhanced_best_speed", "best_speed", "avg_running_cadence", "max_running_cadence"
            }
            lap_raw_fields = {}
            for k, v in vals.items():
                if k not in standard_lap_keys and v is not None:
                    lap_raw_fields[k] = make_val_serializable(v)

            # Extract cadence safely including avg_running_cadence
            avg_cad = vals.get("avg_running_cadence")
            if avg_cad is None:
                avg_cad = vals.get("avg_cadence")
                
            max_cad = vals.get("max_running_cadence")
            if max_cad is None:
                max_cad = vals.get("max_cadence")

            lap_ranges.append({
                "start_ts_utc": datetime.fromtimestamp(lap_start_ms / 1000.0, timezone.utc).isoformat() if lap_start_ms else None,
                "end_ts_utc": datetime.fromtimestamp(lap_end_ms / 1000.0, timezone.utc).isoformat() if lap_end_ms else None,
                "total_elapsed_time_s": float(vals["total_elapsed_time"]) if vals.get("total_elapsed_time") is not None else None,
                "total_timer_time_s": float(vals["total_timer_time"]) if vals.get("total_timer_time") is not None else None,
                "total_distance_m": float(vals["total_distance"]) if vals.get("total_distance") is not None else None,
                "avg_speed_m_s": float(vals.get("enhanced_avg_speed") or vals.get("avg_speed") or 0.0) or None,
                "max_speed_m_s": float(vals.get("enhanced_max_speed") or vals.get("max_speed") or 0.0) or None,
                "avg_heart_rate": int(vals["avg_heart_rate"]) if vals.get("avg_heart_rate") is not None else None,
                "max_heart_rate": int(vals["max_heart_rate"]) if vals.get("max_heart_rate") is not None else None,
                "total_ascent_m": float(vals["total_ascent"]) if vals.get("total_ascent") is not None else None,
                "total_descent_m": float(vals["total_descent"]) if vals.get("total_descent") is not None else None,
                "avg_cadence": int(avg_cad) if avg_cad is not None else None,
                "max_cadence": int(max_cad) if max_cad is not None else None,
                "total_calories": int(vals["total_calories"]) if vals.get("total_calories") is not None else None,
                "best_speed_m_s": float(vals.get("enhanced_best_speed") or vals.get("best_speed") or 0.0) or None,
                "raw_fields": lap_raw_fields
            })

        # Check heart rate zone bounds
        rec_kind_name = str(message.name or "").lower()
        if "zone" in rec_kind_name:
            for field in message.fields:
                field_name = str(field.name or "").lower()
                is_hr_zone = "zone" in field_name and ("heart" in field_name or field_name.startswith("hr_"))
                if is_hr_zone and field.value is not None:
                    try:
                        val = int(field.value)
                        if 40 <= val <= 260:
                            heart_rate_zone_bounds_bpm.append(val)
                    except Exception:
                        pass
        elif message.name == "unknown_216":
            # Extract heart rate zone bounds from Garmin/Apple private message 216
            vals = message.get_values()
            low_bounds = vals.get("unknown_6")
            max_hr = vals.get("unknown_11")
            resting_hr = vals.get("unknown_12")
            durations = vals.get("unknown_2")
            
            if isinstance(low_bounds, (list, tuple)):
                for val in low_bounds:
                    try:
                        v = int(val)
                        if 40 <= v <= 260:
                            heart_rate_zone_bounds_bpm.append(v)
                    except Exception:
                        pass
            elif low_bounds is not None:
                try:
                    v = int(low_bounds)
                    if 40 <= v <= 260:
                        heart_rate_zone_bounds_bpm.append(v)
                except Exception:
                    pass
            
            if max_hr is not None:
                try:
                    v = int(max_hr)
                    if 40 <= v <= 260:
                        heart_rate_zone_bounds_bpm.append(v)
                except Exception:
                    pass

            # Capture durations and values spent in each zone
            hr_zone_times = {
                "record_type": vals.get("unknown_0"),
                "index": vals.get("unknown_1"),
                "zone_durations_ms": list(durations) if isinstance(durations, (list, tuple)) else durations,
                "zone_low_bounds_bpm": list(low_bounds) if isinstance(low_bounds, (list, tuple)) else low_bounds,
                "max_hr_bpm": max_hr,
                "resting_hr_bpm": resting_hr,
                "timestamp": vals.get("unknown_253")
            }

    heart_rate_zone_bounds_bpm = sorted(list(set(heart_rate_zone_bounds_bpm)))

    # Type checks from file_id
    if file_id_type_name is not None:
        type_lower = file_id_type_name.lower()
        is_activity_name = (type_lower == "activity")
        is_activity_code = (type_lower == "4")
        if not (is_activity_name or is_activity_code):
            raise NonActivityFitError(f"non-activity-fit: file_id.type={file_id_type_name}")

    if not min_ts:
        raise ValueError("FIT file had no timestamped records")
    
    end_ts = max_ts if max_ts is not None else min_ts
    
    derive_distance_if_missing(points)
    derive_speed_if_missing(points)
    
    duration_s = max(0.0, (end_ts - min_ts) / 1000.0)
    dist_m = total_distance_m(points)
    start_lat, start_lon = first_valid_coordinates(points)
    
    file_id_combined_name = combine_device_name(file_id_product_name, None, file_id_product)
    
    if not device:
        device = device_info_creator_name or file_id_combined_name or device_info_fallback_name or ""
        
    resolved_serial = file_id_serial_number or device_info_creator_serial or device_info_fallback_serial
    
    # Structure metadata
    import json
    metadata = {
        "record_count": len(points),
        "device": device,
        "sport": sport,
        "sub_sport": sub_sport,
        "source_format": "fit",
        "file_id": {
            "product_name": file_id_combined_name,
            "serial_number": resolved_serial
        },
        "device_info": {
            "creator_product_name": device_info_creator_name,
            "creator_serial_number": device_info_creator_serial,
            "fallback_product_name": device_info_fallback_name,
            "fallback_serial_number": device_info_fallback_serial
        },
        "activity_metrics": {
            "vo2_max": vo2_max
        },
        "heart_rate_zone_bounds_bpm": heart_rate_zone_bounds_bpm,
        "hr_zone_times": hr_zone_times,
        "session": {
            "beginning_body_battery": session_beginning_body_battery,
            "ending_body_battery": session_ending_body_battery,
            "max_heart_rate": session_max_heart_rate,
            "avg_heart_rate": session_avg_heart_rate,
            "max_cadence": session_max_cadence,
            "avg_cadence": session_avg_cadence,
            "total_elapsed_time_s": session_total_elapsed_time_s,
            "total_distance_m": session_total_distance_m,
            "total_calories": session_total_calories,
            "total_ascent_m": session_total_ascent_m,
            "total_descent_m": session_total_descent_m,
            "avg_speed_m_s": session_avg_speed_m_s,
            "max_speed_m_s": session_max_speed_m_s,
            "aerobic_training_effect": session_aerobic_training_effect,
            "anaerobic_training_effect": session_anaerobic_training_effect,
            "recovery_time_hours": session_recovery_time_hours,
            "avg_power_watts": session_avg_power_watts,
            "max_power_watts": session_max_power_watts,
            "avg_temp_c": session_avg_temp_c
        },
        "laps": lap_ranges
    }
    
    activity_name = build_activity_name(file_name, sport, points)
    
    return {
        "file_name": file_name,
        "source_format": "fit",
        "activity_name": activity_name,
        "sport": sport,
        "device": device,
        "start_ts_utc": datetime.fromtimestamp(min_ts / 1000.0, timezone.utc).isoformat(),
        "end_ts_utc": datetime.fromtimestamp(end_ts / 1000.0, timezone.utc).isoformat(),
        "duration_s": duration_s,
        "distance_m": dist_m,
        "start_latitude": start_lat,
        "start_longitude": start_lon,
        "file_hash": file_hash,
        "records": points,
        "metadata_json": json.dumps(metadata)
    }

def parse_tcx_bytes(file_name: str, data: bytes) -> Dict[str, Any]:
    file_hash = sha256_hex(data)
    try:
        xml_str = data.decode("utf-8")
    except Exception:
        raise ValueError("TCX is not valid UTF-8")
        
    try:
        root = ET.fromstring(xml_str)
    except Exception as e:
        raise ValueError(f"failed to parse TCX XML: {e}")

    # Remove namespaces for easy lookup
    for elem in root.iter():
        if '}' in elem.tag:
            elem.tag = elem.tag.split('}', 1)[1]

    activity_node = root.find(".//Activity")
    if activity_node is None:
        raise ValueError("TCX missing Activity node")

    sport = (activity_node.attrib.get("Sport") or "unknown").lower()
    
    device = ""
    creator_node = activity_node.find("Creator")
    if creator_node is not None:
        name_node = creator_node.find("Name")
        prod_node = creator_node.find("ProductID")
        if name_node is not None and name_node.text:
            device = name_node.text.strip()
        elif prod_node is not None and prod_node.text:
            device = prod_node.text.strip()

    points: List[Dict[str, Any]] = []
    min_ts: Optional[int] = None
    max_ts: Optional[int] = None

    for tp in activity_node.findall(".//Trackpoint"):
        time_node = tp.find("Time")
        if time_node is None or not time_node.text:
            continue
        ts = parse_timestamp_ms(time_node.text)
        if ts is None:
            continue

        lat = None
        lon = None
        pos_node = tp.find("Position")
        if pos_node is not None:
            lat_node = pos_node.find("LatitudeDegrees")
            lon_node = pos_node.find("LongitudeDegrees")
            if lat_node is not None and lat_node.text:
                lat = float(lat_node.text)
            if lon_node is not None and lon_node.text:
                lon = float(lon_node.text)

        alt = None
        alt_node = tp.find("AltitudeMeters")
        if alt_node is not None and alt_node.text:
            alt = float(alt_node.text)

        dist = None
        dist_node = tp.find("DistanceMeters")
        if dist_node is not None and dist_node.text:
            dist = float(dist_node.text)

        hr = None
        hr_node = tp.find(".//HeartRateBpm/Value")
        if hr_node is not None and hr_node.text:
            hr = int(hr_node.text)

        cadence = None
        cad_node = tp.find("Cadence")
        if cad_node is not None and cad_node.text:
            cadence = int(cad_node.text)

        speed = None
        power = None
        temp = None

        ext_node = tp.find("Extensions")
        if ext_node is not None:
            for subchild in ext_node.iter():
                name = subchild.tag.lower()
                val = subchild.text.strip() if subchild.text else ""
                if not val:
                    continue
                try:
                    if name == "speed":
                        speed = float(val)
                    elif name in ("watts", "power"):
                        power = int(val)
                    elif name in ("run_cadence", "cadence") and cadence is None:
                        cadence = int(val)
                    elif name == "temperature":
                        temp = float(val)
                except Exception:
                    pass

        min_ts = ts if min_ts is None else min(min_ts, ts)
        max_ts = ts if max_ts is None else max(max_ts, ts)

        points.append({
            "timestamp_ms": ts,
            "latitude": lat,
            "longitude": lon,
            "altitude_m": alt,
            "distance_m": dist,
            "speed_m_s": speed,
            "cadence": cadence,
            "heart_rate": hr,
            "power": power,
            "temperature_c": temp
        })

    if not min_ts:
        raise ValueError("TCX file had no timestamped trackpoints")
        
    end_ts = max_ts if max_ts is not None else min_ts

    derive_distance_if_missing(points)
    derive_speed_if_missing(points)

    duration_s = max(0.0, (end_ts - min_ts) / 1000.0)
    dist_m = total_distance_m(points)
    start_lat, start_lon = first_valid_coordinates(points)

    import json
    metadata = {
        "record_count": len(points),
        "device": device,
        "sport": sport,
        "source_format": "tcx"
    }

    activity_name = build_activity_name(file_name, sport, points)

    return {
        "file_name": file_name,
        "source_format": "tcx",
        "activity_name": activity_name,
        "sport": sport,
        "device": device,
        "start_ts_utc": datetime.fromtimestamp(min_ts / 1000.0, timezone.utc).isoformat(),
        "end_ts_utc": datetime.fromtimestamp(end_ts / 1000.0, timezone.utc).isoformat(),
        "duration_s": duration_s,
        "distance_m": dist_m,
        "start_latitude": start_lat,
        "start_longitude": start_lon,
        "file_hash": file_hash,
        "records": points,
        "metadata_json": json.dumps(metadata)
    }

def parse_gpx_bytes(file_name: str, data: bytes) -> Dict[str, Any]:
    file_hash = sha256_hex(data)
    try:
        xml_str = data.decode("utf-8")
    except Exception:
        raise ValueError("GPX is not valid UTF-8")
        
    try:
        root = ET.fromstring(xml_str)
    except Exception as e:
        raise ValueError(f"failed to parse GPX XML: {e}")

    # Remove namespaces
    for elem in root.iter():
        if '}' in elem.tag:
            elem.tag = elem.tag.split('}', 1)[1]

    if root.tag != "gpx":
        raise ValueError("not a GPX file")

    device = root.attrib.get("creator") or ""
    
    # Find sport type
    type_node = root.find(".//type")
    sport = "unknown"
    if type_node is not None and type_node.text:
        sport = type_node.text.strip().lower()

    points: List[Dict[str, Any]] = []
    min_ts: Optional[int] = None
    max_ts: Optional[int] = None

    for tp in root.findall(".//trkpt"):
        time_node = tp.find("time")
        if time_node is None or not time_node.text:
            continue
        ts = parse_timestamp_ms(time_node.text)
        if ts is None:
            continue

        lat = float(tp.attrib["lat"]) if "lat" in tp.attrib else None
        lon = float(tp.attrib["lon"]) if "lon" in tp.attrib else None

        alt = None
        alt_node = tp.find("ele")
        if alt_node is not None and alt_node.text:
            alt = float(alt_node.text)

        hr = None
        cadence = None
        power = None
        temp = None
        speed = None
        dist = None

        ext_node = tp.find("extensions")
        if ext_node is not None:
            for subchild in ext_node.iter():
                name = subchild.tag.lower()
                val = subchild.text.strip() if subchild.text else ""
                if not val:
                    continue
                try:
                    if name == "hr":
                        hr = int(val)
                    elif name in ("cad", "cadence"):
                        cadence = int(val)
                    elif name in ("power", "watts"):
                        power = int(val)
                    elif name in ("atemp", "temp", "temperature"):
                        temp = float(val)
                    elif name == "speed":
                        speed = float(val)
                    elif name == "distance":
                        dist = float(val)
                except Exception:
                    pass

        min_ts = ts if min_ts is None else min(min_ts, ts)
        max_ts = ts if max_ts is None else max(max_ts, ts)

        points.append({
            "timestamp_ms": ts,
            "latitude": lat,
            "longitude": lon,
            "altitude_m": alt,
            "distance_m": dist,
            "speed_m_s": speed,
            "cadence": cadence,
            "heart_rate": hr,
            "power": power,
            "temperature_c": temp
        })

    if not min_ts:
        raise ValueError("GPX file had no timestamped trackpoints")
        
    end_ts = max_ts if max_ts is not None else min_ts

    derive_distance_if_missing(points)
    derive_speed_if_missing(points)

    duration_s = max(0.0, (end_ts - min_ts) / 1000.0)
    dist_m = total_distance_m(points)
    start_lat, start_lon = first_valid_coordinates(points)

    import json
    metadata = {
        "record_count": len(points),
        "device": device,
        "sport": sport,
        "source_format": "gpx"
    }

    activity_name = build_activity_name(file_name, sport, points)

    return {
        "file_name": file_name,
        "source_format": "gpx",
        "activity_name": activity_name,
        "sport": sport,
        "device": device,
        "start_ts_utc": datetime.fromtimestamp(min_ts / 1000.0, timezone.utc).isoformat(),
        "end_ts_utc": datetime.fromtimestamp(end_ts / 1000.0, timezone.utc).isoformat(),
        "duration_s": duration_s,
        "distance_m": dist_m,
        "start_latitude": start_lat,
        "start_longitude": start_lon,
        "file_hash": file_hash,
        "records": points,
        "metadata_json": json.dumps(metadata)
    }

def move_sync_file_to_incompatible(fit_files_dir: str, source_path: str, file_hash: str):
    import os
    import shutil
    incompatible_dir = os.path.join(fit_files_dir, "incompatible")
    os.makedirs(incompatible_dir, exist_ok=True)
    file_name = os.path.basename(source_path)
    target = os.path.join(incompatible_dir, file_name)
    if os.path.exists(target):
        try:
            with open(target, 'rb') as f:
                existing_hash = sha256_hex(f.read())
            if existing_hash == file_hash:
                os.remove(source_path)
                return
        except Exception:
            pass
        
        stem, ext = os.path.splitext(file_name)
        suffix = file_hash[:8]
        target = os.path.join(incompatible_dir, f"{stem}_{suffix}{ext}")
        if os.path.exists(target):
            try:
                with open(target, 'rb') as f:
                    existing_hash = sha256_hex(f.read())
                if existing_hash == file_hash:
                    os.remove(source_path)
                    return
            except Exception:
                pass
    
    try:
        os.rename(source_path, target)
    except Exception:
        try:
            shutil.copy(source_path, target)
            os.remove(source_path)
        except Exception:
            pass

def persist_fit_file(fit_files_dir: str, original_name: str, bytes_data: bytes, file_hash: str):
    import os
    os.makedirs(fit_files_dir, exist_ok=True)
    sanitized = os.path.basename(original_name)
    target = os.path.join(fit_files_dir, sanitized)
    if os.path.exists(target):
        try:
            with open(target, 'rb') as f:
                existing_hash = sha256_hex(f.read())
            if existing_hash == file_hash:
                return
        except Exception:
            pass
        
        stem, ext = os.path.splitext(sanitized)
        suffix = file_hash[:8]
        target = os.path.join(fit_files_dir, f"{stem}_{suffix}{ext}")
        if os.path.exists(target):
            try:
                with open(target, 'rb') as f:
                    existing_hash = sha256_hex(f.read())
                if existing_hash == file_hash:
                    return
            except Exception:
                pass

    with open(target, 'wb') as f:
        f.write(bytes_data)

