# -*- coding: utf-8 -*-
import datetime
import gc
import json
import os
import re
import sqlite3
import sys
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests
import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

ADDON = xbmcaddon.Addon("script.fentastic.helper")
ADDON_PATH = ADDON.getAddonInfo("path")

CACHE_TTL_SECS = 7 * 86400
_CACHE_LOCK = threading.Lock()
_MEM_CACHE = OrderedDict()
_MEM_CACHE_MAX = 12
_MAX_CACHED_DIALOGS = 3
_LOCAL_MEDIA_LOCK = threading.Lock()
_LOCAL_MEDIA_CACHE = {"ts": 0.0, "data": None}
_TMDBH_SETTINGS_LOCK = threading.Lock()
_TMDBH_SETTINGS_CACHE = {"ts": 0.0, "data": None}
_HTTP_SESSION = requests.Session()
_INITIAL_CAROUSEL_COUNT = 16
_PROGRESSIVE_CHUNK_SIZE = 24
_OSD_LOCK = threading.Lock()
_OSD_CACHE = OrderedDict()
_OSD_CACHE_MAX = 4
_OSD_INFLIGHT = set()
_OSD_FIRST_CHUNK = 10
_OSD_CHUNK_SIZE = 16

ACTION_MOVE_UP = 3
ACTION_SELECT = 7
ACTION_PARENT_DIR = 9
ACTION_PREVIOUS_MENU = 10
ACTION_NAV_BACK = 92
ACTION_PLAYER_PLAY = 79

NO_TRANSLATION_PLOT = "Sin traducción al español disponible (no cuenta con sinopsis en español de México ni castellano)."
NO_TRANSLATION_BIO = "Sin traducción al español disponible (no cuenta con biografía en español de México ni castellano)."

# Tablas exactas de resolución de plugin.video.themoviedb.helper/resources/tmdbhelper/lib/addon/consts.py
_QUALITY_POSTER = ("w780", "w500", "w500", "w342", "original")
_QUALITY_FANART = ("original", "w1280", "w1280", "w780", "original")
_QUALITY_THUMBS = ("original", "w1280", "w780", "w780", "original")
_QUALITY_CLOGOS = ("original", "w500", "w500", "w300", "original")
_SIZE_RE = re.compile(r"^(https?://image\.tmdb\.org/t/p/)(?:original|w\d+|h\d+[^/]*)(/.*)$", re.I)

_TMDB_FALLBACK_URL = "https://api.themoviedb.org/3/"
_TMDB_ALT_URL = "https://api.tmdb.org/3/"
_TMDB_FALLBACK_KEY = "a07324c669cac4d96789197134ce272b"

_TMDBH_IMPORT_LOCK = threading.Lock()
_TMDBH_INITIALIZED = False


def _get_skin_path():
    return ADDON_PATH


def _ensure_tmdbhelper_modules():
    global _TMDBH_INITIALIZED
    with _TMDBH_IMPORT_LOCK:
        if _TMDBH_INITIALIZED:
            return True
        try:
            for dep in ("script.module.jurialmunkey", "plugin.video.themoviedb.helper"):
                try:
                    dep_path = xbmcaddon.Addon(dep).getAddonInfo("path")
                except Exception:
                    dep_path = ""
                if dep_path:
                    mod_dir = os.path.join(dep_path, "resources", "modules")
                    if os.path.isdir(mod_dir) and mod_dir not in sys.path:
                        sys.path.insert(0, mod_dir)
            _TMDBH_INITIALIZED = True
            return True
        except Exception:
            _TMDBH_INITIALIZED = True
            return False


def _safe_int_setting(addon_obj, key, default_val):
    try:
        raw = addon_obj.getSetting(key)
        if raw is None or str(raw).strip() == "":
            return default_val
        return int(float(str(raw).strip()))
    except Exception:
        return default_val


def _safe_bool_setting(addon_obj, key, default_val=False):
    try:
        raw = str(addon_obj.getSetting(key) or "").strip().lower()
        if not raw:
            return default_val
        return raw in ("true", "1", "yes")
    except Exception:
        return default_val


def _get_tmdbh_settings(max_age=15.0):
    now = datetime.datetime.now().timestamp()
    with _TMDBH_SETTINGS_LOCK:
        cached = _TMDBH_SETTINGS_CACHE.get("data")
        if cached is not None and (now - float(_TMDBH_SETTINGS_CACHE.get("ts") or 0.0)) < max_age:
            return cached
    defaults = {
        "installed": False,
        "artwork_quality": 0,
        "artwork_quality_poster": -1,
        "artwork_quality_fanart": -1,
        "mpaa_prefix": "",
        "seasons_specials": False,
        "hide_unaired_episodes": True,
        "hide_unaired_movies": True,
        "use_alternate_api_url": False,
        "ignore_regionreleasefilter": False,
        "fanarttv_lookup": False,
        "regional_prefer": False,
    }
    try:
        helper = xbmcaddon.Addon("plugin.video.themoviedb.helper")
        defaults["installed"] = True
        defaults["artwork_quality"] = max(0, min(4, _safe_int_setting(helper, "artwork_quality", 0)))
        defaults["artwork_quality_poster"] = _safe_int_setting(helper, "artwork_quality_poster", -1)
        defaults["artwork_quality_fanart"] = _safe_int_setting(helper, "artwork_quality_fanart", -1)
        try:
            mp = str(helper.getSetting("mpaa_prefix") or "").strip()
            defaults["mpaa_prefix"] = (mp + " ") if mp else ""
        except Exception:
            pass
        defaults["seasons_specials"] = _safe_bool_setting(helper, "seasons_specials", False)
        defaults["hide_unaired_episodes"] = _safe_bool_setting(helper, "hide_unaired_episodes", True)
        defaults["hide_unaired_movies"] = _safe_bool_setting(helper, "hide_unaired_movies", True)
        defaults["use_alternate_api_url"] = _safe_bool_setting(helper, "use_alternate_api_url", False)
        defaults["ignore_regionreleasefilter"] = _safe_bool_setting(helper, "ignore_regionreleasefilter", False)
        defaults["fanarttv_lookup"] = _safe_bool_setting(helper, "fanarttv_lookup", False)
        defaults["regional_prefer"] = _safe_bool_setting(helper, "regional_prefer", False)
    except Exception:
        pass

    q_gen = defaults["artwork_quality"]
    q_pos = defaults["artwork_quality_poster"] if 0 <= defaults["artwork_quality_poster"] <= 4 else q_gen
    q_fan = defaults["artwork_quality_fanart"] if 0 <= defaults["artwork_quality_fanart"] <= 4 else q_gen
    defaults["size_poster"] = _QUALITY_POSTER[q_pos]
    defaults["size_profile"] = _QUALITY_POSTER[q_pos]
    defaults["size_fanart"] = _QUALITY_FANART[q_fan]
    defaults["size_thumb"] = _QUALITY_THUMBS[q_fan]
    defaults["size_logo"] = _QUALITY_CLOGOS[q_gen]
    defaults["cache_sig"] = "%s_%s_%s_%s_%s_%s" % (
        q_gen,
        q_pos,
        q_fan,
        int(defaults["seasons_specials"]),
        int(defaults["hide_unaired_episodes"]),
        int(defaults["hide_unaired_movies"]),
    )
    with _TMDBH_SETTINGS_LOCK:
        _TMDBH_SETTINGS_CACHE["data"] = defaults
        _TMDBH_SETTINGS_CACHE["ts"] = datetime.datetime.now().timestamp()
    return defaults


def _tmdbh_image_url(path, kind="poster", cfg=None):
    if not path:
        return ""
    s = str(path).strip()
    if s.startswith(("http://", "https://", "image://", "special://")):
        return _normalize_tmdbh_url(s, kind=kind, cfg=cfg)
    if not s.startswith("/"):
        s = "/" + s
    cfg = cfg or _get_tmdbh_settings()
    size_key = "size_" + (kind if kind in ("poster", "profile", "fanart", "thumb", "logo") else "poster")
    return "https://image.tmdb.org/t/p/%s%s" % (cfg.get(size_key, "w500"), s)


def _normalize_tmdbh_url(url, kind="poster", cfg=None):
    if not url:
        return ""
    u = str(url).strip()
    m = _SIZE_RE.match(u)
    if not m:
        return u
    cfg = cfg or _get_tmdbh_settings()
    size_key = "size_" + (kind if kind in ("poster", "profile", "fanart", "thumb", "logo") else "poster")
    return "%s%s%s" % (m.group(1), cfg.get(size_key, "w500"), m.group(2))


def _get_language_codes():
    # Prioridad fija solicitada: Español México -> fallback Castellano
    return "es-MX", "es", "MX"


def _get_cache_db_path():
    profile = xbmcvfs.translatePath("special://profile/addon_data/script.fentastic.helper/")
    if profile and not os.path.exists(profile):
        try:
            os.makedirs(profile, exist_ok=True)
        except Exception:
            pass
    return os.path.join(profile, "embuary_tmdb_cache.db")


def _cache_get(key):
    now = int(datetime.datetime.now().timestamp())
    with _CACHE_LOCK:
        mem = _MEM_CACHE.get(key)
        if mem and mem[0] > now:
            _MEM_CACHE.move_to_end(key)
            return mem[1]
        if key in _MEM_CACHE:
            _MEM_CACHE.pop(key, None)
        db_path = _get_cache_db_path()
        con = None
        try:
            con = sqlite3.connect(db_path, timeout=5.0)
            con.execute("CREATE TABLE IF NOT EXISTS cache (k TEXT PRIMARY KEY, exp INTEGER, v TEXT)")
            row = con.execute("SELECT exp, v FROM cache WHERE k=?", (key,)).fetchone()
            if row and row[0] > now:
                val = json.loads(row[1])
                _MEM_CACHE[key] = (row[0], val)
                _MEM_CACHE.move_to_end(key)
                while len(_MEM_CACHE) > _MEM_CACHE_MAX:
                    _MEM_CACHE.popitem(last=False)
                return val
        except Exception:
            pass
        finally:
            if con:
                try:
                    con.close()
                except Exception:
                    pass
    return None


def _cache_set(key, val, ttl=CACHE_TTL_SECS):
    if val is None:
        return
    exp = int(datetime.datetime.now().timestamp()) + ttl
    with _CACHE_LOCK:
        _MEM_CACHE[key] = (exp, val)
        _MEM_CACHE.move_to_end(key)
        while len(_MEM_CACHE) > _MEM_CACHE_MAX:
            _MEM_CACHE.popitem(last=False)
        db_path = _get_cache_db_path()
        con = None
        try:
            con = sqlite3.connect(db_path, timeout=5.0)
            con.execute("CREATE TABLE IF NOT EXISTS cache (k TEXT PRIMARY KEY, exp INTEGER, v TEXT)")
            con.execute(
                "INSERT OR REPLACE INTO cache (k, exp, v) VALUES (?, ?, ?)",
                (key, exp, json.dumps(val, ensure_ascii=False)),
            )
            con.commit()
        except Exception:
            pass
        finally:
            if con:
                try:
                    con.close()
                except Exception:
                    pass


def _json_rpc(method, params=None):
    payload = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params:
        payload["params"] = params
    try:
        resp = xbmc.executeJSONRPC(json.dumps(payload))
        return json.loads(resp) if resp else {}
    except Exception:
        return {}


def _tmdbh_directory(info, tmdb_type="", tmdb_id="", season="", **extra):
    q = {"info": info}
    if tmdb_type:
        q["tmdb_type"] = tmdb_type
    if tmdb_id:
        q["tmdb_id"] = str(tmdb_id)
    if season != "" and season is not None:
        q["season"] = str(season)
    for k, v in (extra or {}).items():
        if v is not None and str(v) != "":
            q[k] = str(v)
    url = "plugin://plugin.video.themoviedb.helper/?" + urlencode(q)
    props = [
        "title",
        "originaltitle",
        "year",
        "plot",
        "tagline",
        "rating",
        "votes",
        "mpaa",
        "genre",
        "country",
        "studio",
        "runtime",
        "premiered",
        "season",
        "episode",
        "showtitle",
        "art",
        "uniqueid",
        "cast",
        "file",
        "playcount",
        "watchedepisodes",
        "thumbnail",
        "fanart",
        "customproperties",
    ]
    res = _json_rpc("Files.GetDirectory", {"directory": url, "media": "files", "properties": props})
    return (res.get("result") or {}).get("files") or []


def _index_local_list(items):
    by_imdb = {}
    by_ty = {}
    for item in (items or []):
        ext = str(item.get("imdbnumber") or "").strip()
        if ext and ext not in by_imdb:
            by_imdb[ext] = item
        yr = str(item.get("year") or "").strip()
        if yr:
            for k in ("title", "originaltitle"):
                val = (item.get(k) or "").strip().lower()
                if val and (val, yr) not in by_ty:
                    by_ty[(val, yr)] = item
    return {"items": items or [], "by_imdb": by_imdb, "by_ty": by_ty}


def _get_local_media():
    movies = []
    shows = []
    try:
        r_m = _json_rpc("VideoLibrary.GetMovies", {"properties": ["title", "originaltitle", "year", "playcount", "imdbnumber", "file"]})
        movies = (r_m.get("result") or {}).get("movies") or []
    except Exception:
        movies = []
    try:
        r_s = _json_rpc(
            "VideoLibrary.GetTVShows",
            {"properties": ["title", "originaltitle", "year", "playcount", "episode", "watchedepisodes", "imdbnumber"]},
        )
        shows = (r_s.get("result") or {}).get("tvshows") or []
    except Exception:
        shows = []
    return {"movies": _index_local_list(movies), "shows": _index_local_list(shows)}


def _get_local_media_cached(max_age=30.0):
    now = datetime.datetime.now().timestamp()
    with _LOCAL_MEDIA_LOCK:
        cached = _LOCAL_MEDIA_CACHE.get("data")
        if cached is not None and (now - float(_LOCAL_MEDIA_CACHE.get("ts") or 0.0)) < max_age:
            return cached
    data = _get_local_media()
    with _LOCAL_MEDIA_LOCK:
        _LOCAL_MEDIA_CACHE["data"] = data
        _LOCAL_MEDIA_CACHE["ts"] = datetime.datetime.now().timestamp()
    return data


def _extract_tmdbh_watched(row):
    if not row:
        return 0, "", ""
    cp = row.get("customproperties") or {}
    pc = int(row.get("playcount") or 0)
    wat = row.get("watchedepisodes")
    if wat in (None, ""):
        wat = cp.get("watchedepisodes")
    tot = cp.get("totalepisodes") or cp.get("airedepisodes") or ""
    wat_str = str(int(wat)) if str(wat or "").isdigit() and int(wat) > 0 else ""
    tot_str = str(int(tot)) if str(tot or "").isdigit() and int(tot) > 0 else ""
    return pc, wat_str, tot_str


def _tmdb_query(action, call=None, get=None, get2=None, get3=None, get4=None, get5=None, params=None, use_language=True, language_override=None):
    lang_code = language_override or "es-MX"
    parts = [str(action)]
    for part in (call, get, get2, get3, get4, get5):
        if part is not None and str(part) != "":
            parts.append(str(part))

    # Intentar primero vía cliente oficial de TMDb Helper (tmdbhelper_lib.api.tmdb.api.TMDb)
    if _ensure_tmdbhelper_modules():
        try:
            from tmdbhelper_lib.api.tmdb.api import TMDb as TMDbHelperClient

            client = TMDbHelperClient(api_key=_TMDB_FALLBACK_KEY, language=lang_code)
            kw = dict(params or {})
            data = client.get_response_json(*parts, **kw)
            if isinstance(data, dict) and data and not data.get("status_code"):
                return data
        except Exception:
            pass

    cfg = _get_tmdbh_settings()
    base_url = _TMDB_ALT_URL if cfg.get("use_alternate_api_url") else _TMDB_FALLBACK_URL
    urlargs = {"api_key": _TMDB_FALLBACK_KEY}
    if use_language:
        urlargs["language"] = lang_code
    if params:
        urlargs.update(params)
    url = "/".join([base_url.rstrip("/")] + parts) + "?" + urlencode(urlargs)

    for _ in range(3):
        try:
            r = _HTTP_SESSION.get(url, timeout=6)
            if r.status_code >= 500:
                xbmc.sleep(350)
                continue
            if not r.ok:
                return None
            return r.json()
        except Exception:
            xbmc.sleep(350)
    return None


def _date_year(date_str):
    if not date_str:
        return ""
    s = str(date_str).strip()
    return s[:4] if len(s) >= 4 else ""


def _date_format(date_str):
    if not date_str:
        return ""
    s = str(date_str).strip()
    try:
        dt = datetime.datetime.strptime(s[:10], "%Y-%m-%d")
        return dt.strftime("%d/%m/%Y")
    except Exception:
        return s


def _calc_age(birthday, deathday=None):
    if not birthday:
        return ""
    try:
        born = [int(x) for x in str(birthday)[:10].split("-")]
        if deathday:
            ref = [int(x) for x in str(deathday)[:10].split("-")]
        else:
            today = datetime.date.today()
            ref = [today.year, today.month, today.day]
        age = ref[0] - born[0]
        if len(born) >= 3 and (ref[1] < born[1] or (ref[1] == born[1] and ref[2] < born[2])):
            age -= 1
        return str(age) if age >= 0 else ""
    except Exception:
        return ""


def _format_currency(val):
    try:
        num = int(val or 0)
        return "${:,.0f}".format(num) if num > 0 else ""
    except Exception:
        return ""


def _clean_text(txt):
    return (txt or "").replace("&amp;", "&").strip()


def _pick_spanish_from_translations(item, key, fallback_empty=NO_TRANSLATION_PLOT, allow_raw_if_no_translations=False):
    translations = (item.get("translations") or {}).get("translations") or []
    mx_val = ""
    es_val = ""
    en_val = ""
    for tr in translations:
        lang = (tr.get("iso_639_1") or "").lower()
        country = (tr.get("iso_3166_1") or "").upper()
        txt = _clean_text((tr.get("data") or {}).get(key))
        if not txt:
            continue
        if lang == "es" and country == "MX" and not mx_val:
            mx_val = txt
        elif lang == "es" and country == "ES" and not es_val:
            es_val = txt
        elif lang == "en" and not en_val:
            en_val = txt

    if mx_val:
        return mx_val
    if es_val:
        return es_val

    if allow_raw_if_no_translations and not translations:
        raw = _clean_text(item.get(key))
        if raw and (not en_val or raw != en_val):
            return raw

    return fallback_empty


def _resolve_spanish_triplet(txt_mx, txt_es, txt_en="", fallback_empty=NO_TRANSLATION_PLOT):
    mx = _clean_text(txt_mx)
    es = _clean_text(txt_es)
    en = _clean_text(txt_en)
    if mx and (not en or len(mx) < 12 or mx != en):
        return mx
    if es and (not en or len(es) < 12 or es != en):
        return es
    return fallback_empty


def _resolve_spanish_title(item, es_item=None):
    translations = (item.get("translations") or {}).get("translations") or []
    for target_country in ("MX", "ES"):
        for tr in translations:
            if (tr.get("iso_639_1") or "").lower() == "es" and (tr.get("iso_3166_1") or "").upper() == target_country:
                d = tr.get("data") or {}
                t = _clean_text(d.get("title") or d.get("name"))
                if t:
                    return t
    raw = _clean_text(item.get("title") or item.get("name"))
    if raw:
        return raw
    if es_item:
        alt = _clean_text(es_item.get("title") or es_item.get("name"))
        if alt:
            return alt
    return _clean_text(item.get("original_title") or item.get("original_name"))


def _is_unaired(date_str):
    if not date_str:
        return False
    s = str(date_str)[:10]
    if len(s) != 10:
        return False
    try:
        dt = datetime.datetime.strptime(s, "%Y-%m-%d").date()
        return dt > datetime.date.today()
    except Exception:
        return False


def _join_names(items, key="name"):
    if not items:
        return ""
    return ", ".join(str(x.get(key, "")).strip() for x in items if x.get(key))


def _join_crew(crew, key_is, val_is):
    if not crew:
        return ""
    seen = []
    for x in crew:
        if x.get(key_is) == val_is and x.get("name") and x["name"] not in seen:
            seen.append(x["name"])
    return ", ".join(seen)


def _get_cert(item, cfg=None):
    cfg = cfg or _get_tmdbh_settings()
    prefix = cfg.get("mpaa_prefix") or ""
    mpaa = ""
    fallback = ""
    if item.get("content_ratings"):
        for c in (item["content_ratings"].get("results") or []):
            iso = c.get("iso_3166_1")
            if iso == "MX" and c.get("rating"):
                mpaa = c["rating"]
                break
            if iso in ("ES", "US") and c.get("rating") and not fallback:
                fallback = c["rating"]
    elif item.get("release_dates"):
        for c in (item["release_dates"].get("results") or []):
            iso = c.get("iso_3166_1")
            rels = c.get("release_dates") or []
            cert = next((r.get("certification") for r in rels if r.get("certification")), "")
            if iso == "MX" and cert:
                mpaa = cert
                break
            if iso in ("ES", "US") and cert and not fallback:
                fallback = cert
    val = (mpaa or fallback or "").strip()
    if not val:
        return ""
    if prefix and not val.lower().startswith(prefix.strip().lower()):
        return prefix + val
    return val


def _check_local_db(local_items, title, original_title, year_date, external_id=""):
    local = {
        "dbid": -1,
        "playcount": 0,
        "episodes": "",
        "watchedepisodes": "",
        "unwatchedepisodes": "",
        "file": "",
    }
    if not local_items:
        return local
    tmdb_year = _date_year(year_date)
    matched_item = None
    if isinstance(local_items, dict):
        ext_s = str(external_id or "").strip()
        if ext_s:
            matched_item = (local_items.get("by_imdb") or {}).get(ext_s)
        if matched_item is None and tmdb_year:
            by_ty = local_items.get("by_ty") or {}
            for cand in ((title or "").strip().lower(), (original_title or "").strip().lower()):
                if cand:
                    matched_item = by_ty.get((cand, tmdb_year))
                    if matched_item is not None:
                        break
    else:
        for item in local_items:
            matched = False
            if external_id and str(item.get("imdbnumber") or "") == str(external_id):
                matched = True
            elif tmdb_year and str(item.get("year") or "") == tmdb_year:
                t_low = (title or "").lower()
                o_low = (original_title or "").lower()
                if (item.get("title") or "").lower() in (t_low, o_low) or (item.get("originaltitle") or "").lower() in (t_low, o_low):
                    matched = True
            if matched:
                matched_item = item
                break
    if matched_item is not None:
        local["dbid"] = matched_item.get("movieid") or matched_item.get("tvshowid") or -1
        local["playcount"] = int(matched_item.get("playcount") or 0)
        local["file"] = matched_item.get("file") or ""
        ep_tot = matched_item.get("episodes") or matched_item.get("episode") or 0
        ep_wat = matched_item.get("watchedepisodes") or 0
        if ep_tot:
            local["episodes"] = str(ep_tot)
            local["watchedepisodes"] = str(ep_wat)
            local["unwatchedepisodes"] = str(max(0, int(ep_tot) - int(ep_wat)))
    return local


def _merge_tmdbh_art(dir_items_by_id):
    out = {}
    for row in (dir_items_by_id or []):
        uid = str((row.get("uniqueid") or {}).get("tmdb") or (row.get("customproperties") or {}).get("tmdb_id") or "")
        if uid:
            out[uid] = row
    return out


def _make_person_item(item, local_movies_count=0, local_tv_count=0, hero_fanart="", cfg=None, tmdbh_det=None):
    cfg = cfg or _get_tmdbh_settings()
    g = item.get("gender")
    gender = "Masculino" if g == 2 else ("Femenino" if g == 1 else "")
    dept_map = {
        "Acting": "Actuación",
        "Directing": "Dirección",
        "Writing": "Guion",
        "Production": "Producción",
        "Sound": "Música / Sonido",
    }
    dept = dept_map.get(item.get("known_for_department") or "", item.get("known_for_department") or "")
    thumb = _tmdbh_image_url(item.get("profile_path"), "profile", cfg)
    if not thumb and tmdbh_det:
        thumb = _normalize_tmdbh_url((tmdbh_det.get("art") or {}).get("thumb") or tmdbh_det.get("thumbnail") or "", "profile", cfg)
    bio = _pick_spanish_from_translations(item, "biography", fallback_empty=NO_TRANSLATION_BIO)

    li = xbmcgui.ListItem(label=item.get("name") or "")
    li.setProperty("birthyear", _date_year(item.get("birthday")))
    li.setProperty("birthday", _date_format(item.get("birthday")))
    li.setProperty("deathday", _date_format(item.get("deathday")))
    li.setProperty("age", _calc_age(item.get("birthday"), item.get("deathday")))
    li.setProperty("biography", bio)
    li.setProperty("place_of_birth", (item.get("place_of_birth") or "").strip())
    li.setProperty("known_for_department", dept)
    li.setProperty("gender", gender)
    li.setProperty("LocalMovies", str(local_movies_count))
    li.setProperty("LocalTVShows", str(local_tv_count))
    li.setProperty("LocalMedia", str(local_movies_count + local_tv_count))
    li.setProperty("id", str(item.get("id") or ""))
    li.setProperty("tmdb_id", str(item.get("id") or ""))
    li.setProperty("call", "person")
    li.setArt({"icon": "DefaultActor.png", "thumb": thumb, "poster": thumb, "fanart": _normalize_tmdbh_url(hero_fanart, "fanart", cfg)})
    return li


def _make_movie_item(item, local_items=None, full_info=False, cfg=None, tmdbh_row=None, plot_override=None, title_override=None):
    cfg = cfg or _get_tmdbh_settings()
    t_art = (tmdbh_row or {}).get("art") or {}
    poster = _normalize_tmdbh_url(t_art.get("poster") or t_art.get("thumb") or "", "poster", cfg) or _tmdbh_image_url(item.get("poster_path"), "poster", cfg)
    backdrop = _normalize_tmdbh_url(t_art.get("fanart") or "", "fanart", cfg) or _tmdbh_image_url(item.get("backdrop_path"), "fanart", cfg)
    clearlogo = _normalize_tmdbh_url(t_art.get("clearlogo") or "", "logo", cfg)

    title = title_override or _resolve_spanish_title(item)
    orig = item.get("original_title") or ""
    imdb_id = item.get("imdb_id") or ((tmdbh_row or {}).get("uniqueid") or {}).get("imdb") or ""
    premiered = item.get("release_date") or ""
    if premiered in ("2999-01-01", "1900-01-01"):
        premiered = ""
    runtime_min = int(item.get("runtime") or 0)
    if not runtime_min and tmdbh_row and tmdbh_row.get("runtime"):
        runtime_min = int(int(tmdbh_row["runtime"]) // 60)
    duration = runtime_min * 60 if runtime_min > 0 else 0
    local = _check_local_db(local_items, title, orig, premiered, imdb_id)

    if plot_override is not None:
        plot = plot_override
    elif full_info:
        plot = _pick_spanish_from_translations(item, "overview", fallback_empty=NO_TRANSLATION_PLOT)
    else:
        plot = item.get("_spanish_plot") or NO_TRANSLATION_PLOT

    tagline = ""
    if full_info:
        tagline = _pick_spanish_from_translations(item, "tagline", fallback_empty="")

    th_pc, _, _ = _extract_tmdbh_watched(tmdbh_row)
    playcount = local["playcount"] or th_pc
    li = xbmcgui.ListItem(label=title)
    info_dict = {
        "title": title,
        "originaltitle": orig,
        "playcount": playcount,
        "imdbnumber": imdb_id,
        "rating": item.get("vote_average") or 0,
        "votes": str(item.get("vote_count") or ""),
        "premiered": premiered,
        "year": int(_date_year(premiered)) if _date_year(premiered).isdigit() else 0,
        "mpaa": _get_cert(item, cfg) or ((tmdbh_row or {}).get("mpaa") or ""),
        "tagline": tagline,
        "duration": duration,
        "status": item.get("status") or "",
        "plot": plot,
        "director": _join_crew(item.get("crew"), "job", "Director"),
        "writer": _join_crew(item.get("crew"), "department", "Writing"),
        "country": _join_names(item.get("production_countries")),
        "genre": _join_names(item.get("genres")) or ", ".join((tmdbh_row or {}).get("genre") or []),
        "studio": _join_names(item.get("production_companies")) or ", ".join((tmdbh_row or {}).get("studio") or []),
        "mediatype": "movie",
    }
    if local["dbid"] > 0:
        info_dict["dbid"] = local["dbid"]
    li.setInfo("video", info_dict)
    art_map = {"icon": "DefaultVideo.png", "thumb": poster, "poster": poster, "fanart": backdrop}
    if clearlogo:
        art_map["clearlogo"] = clearlogo
    li.setArt(art_map)
    li.setProperty("role", item.get("character") or "")
    li.setProperty("rating_str", "{:.1f}".format(float(item.get("vote_average") or 0)) if item.get("vote_average") else "")
    li.setProperty("duration_min", "{} min".format(runtime_min) if runtime_min > 0 else "")
    li.setProperty("budget", _format_currency(item.get("budget")))
    li.setProperty("revenue", _format_currency(item.get("revenue")))
    li.setProperty("file", local.get("file") or "")
    li.setProperty("id", str(item.get("id") or ""))
    li.setProperty("tmdb_id", str(item.get("id") or ""))
    li.setProperty("imdb_id", str(imdb_id))
    li.setProperty("call", "movie")
    li.setProperty("is_local", "true" if local["dbid"] > 0 else "")
    li.setProperty("is_watched", "true" if playcount > 0 else "")

    if full_info and item.get("belongs_to_collection"):
        col = item["belongs_to_collection"]
        li.setProperty("collection", col.get("name") or "")
        li.setProperty("collection_id", str(col.get("id") or ""))
    return li, (local["dbid"] > 0)


def _make_tvshow_item(item, local_items=None, full_info=False, cfg=None, tmdbh_row=None, plot_override=None, title_override=None):
    cfg = cfg or _get_tmdbh_settings()
    t_art = (tmdbh_row or {}).get("art") or {}
    poster = _normalize_tmdbh_url(t_art.get("poster") or t_art.get("thumb") or "", "poster", cfg) or _tmdbh_image_url(item.get("poster_path"), "poster", cfg)
    backdrop = _normalize_tmdbh_url(t_art.get("fanart") or "", "fanart", cfg) or _tmdbh_image_url(item.get("backdrop_path"), "fanart", cfg)
    clearlogo = _normalize_tmdbh_url(t_art.get("clearlogo") or "", "logo", cfg)

    title = title_override or _resolve_spanish_title(item)
    orig = item.get("original_name") or ""
    ext = item.get("external_ids") or {}
    imdb_id = ext.get("imdb_id") or ((tmdbh_row or {}).get("uniqueid") or {}).get("imdb") or ""
    tvdb_id = ext.get("tvdb_id") or ((tmdbh_row or {}).get("uniqueid") or {}).get("tvdb") or ""
    premiered = item.get("first_air_date") or ""
    if premiered in ("2999-01-01", "1900-01-01"):
        premiered = ""
    local = _check_local_db(local_items, title, orig, premiered, tvdb_id or imdb_id)

    if plot_override is not None:
        plot = plot_override
    elif full_info:
        plot = _pick_spanish_from_translations(item, "overview", fallback_empty=NO_TRANSLATION_PLOT)
    else:
        plot = item.get("_spanish_plot") or NO_TRANSLATION_PLOT

    th_pc, th_wat, th_tot = _extract_tmdbh_watched(tmdbh_row)
    tot_eps_num = int(item.get("number_of_episodes") or local["episodes"] or th_tot or 0)
    wat_str = local["watchedepisodes"] or th_wat
    wat_num = int(wat_str) if str(wat_str).isdigit() else 0
    playcount = local["playcount"] or th_pc
    if wat_num > 0 and tot_eps_num > 0 and wat_num >= tot_eps_num:
        playcount = max(playcount, 1)

    li = xbmcgui.ListItem(label=title)
    info_dict = {
        "title": title,
        "originaltitle": orig,
        "playcount": playcount,
        "status": item.get("status") or "",
        "rating": item.get("vote_average") or 0,
        "votes": str(item.get("vote_count") or ""),
        "imdbnumber": imdb_id,
        "premiered": premiered,
        "year": int(_date_year(premiered)) if _date_year(premiered).isdigit() else 0,
        "mpaa": _get_cert(item, cfg) or ((tmdbh_row or {}).get("mpaa") or ""),
        "season": int(item.get("number_of_seasons") or 0),
        "episode": int(item.get("number_of_episodes") or 0),
        "plot": plot,
        "director": _join_names(item.get("created_by")),
        "genre": _join_names(item.get("genres")) or ", ".join((tmdbh_row or {}).get("genre") or []),
        "studio": _join_names(item.get("networks")) or ", ".join((tmdbh_row or {}).get("studio") or []),
        "mediatype": "tvshow",
    }
    if local["dbid"] > 0:
        info_dict["dbid"] = local["dbid"]
    li.setInfo("video", info_dict)
    art_map = {"icon": "DefaultVideo.png", "thumb": poster, "poster": poster, "fanart": backdrop}
    if clearlogo:
        art_map["clearlogo"] = clearlogo
    li.setArt(art_map)
    li.setProperty("TotalEpisodes", str(tot_eps_num or ""))
    li.setProperty("TotalSeasons", str(item.get("number_of_seasons") or ""))
    li.setProperty("WatchedEpisodes", str(wat_num) if wat_num > 0 else "")
    unwatched_str = local["unwatchedepisodes"] or (str(max(0, tot_eps_num - wat_num)) if (tot_eps_num > 0 and wat_num > 0) else "")
    li.setProperty("UnWatchedEpisodes", unwatched_str)
    li.setProperty("role", item.get("character") or "")
    li.setProperty("rating_str", "{:.1f}".format(float(item.get("vote_average") or 0)) if item.get("vote_average") else "")
    li.setProperty("tvdb_id", str(tvdb_id))
    li.setProperty("imdb_id", str(imdb_id))
    li.setProperty("id", str(item.get("id") or ""))
    li.setProperty("tmdb_id", str(item.get("id") or ""))
    li.setProperty("call", "tv")
    li.setProperty("is_local", "true" if local["dbid"] > 0 else "")
    li.setProperty("is_watched", "true" if playcount > 0 else "")
    return li, (local["dbid"] > 0)


def _make_season_item(season_item, tvshow_details, full_info=False, cfg=None, plot_override=None, tmdbh_row=None):
    cfg = cfg or _get_tmdbh_settings()
    backdrop = _tmdbh_image_url(tvshow_details.get("backdrop_path"), "fanart", cfg)
    poster_path = season_item.get("poster_path") or tvshow_details.get("poster_path")
    poster = _tmdbh_image_url(poster_path, "poster", cfg)
    show_title = _resolve_spanish_title(tvshow_details)
    s_num = str(season_item.get("season_number") if season_item.get("season_number") is not None else "")
    ep_count = len(season_item.get("episodes") or []) or int(season_item.get("episode_count") or 0)
    premiered = season_item.get("air_date") or ""
    if plot_override is not None:
        plot = plot_override
    elif full_info:
        plot = _pick_spanish_from_translations(season_item, "overview", fallback_empty=NO_TRANSLATION_PLOT)
    else:
        plot = _clean_text(season_item.get("overview")) or NO_TRANSLATION_PLOT

    th_pc, th_wat, th_tot = _extract_tmdbh_watched(tmdbh_row)
    wat_num = int(th_wat) if str(th_wat).isdigit() else 0
    air_ref = int(th_tot) if str(th_tot).isdigit() and int(th_tot) > 0 else ep_count
    playcount = th_pc or (1 if (wat_num > 0 and air_ref > 0 and wat_num >= air_ref) else 0)

    li = xbmcgui.ListItem(label=season_item.get("name") or ("Temporada " + s_num))
    li.setInfo(
        "video",
        {
            "title": season_item.get("name") or ("Temporada " + s_num),
            "tvshowtitle": show_title,
            "playcount": playcount,
            "premiered": premiered,
            "year": int(_date_year(premiered)) if _date_year(premiered).isdigit() else 0,
            "episode": ep_count,
            "season": int(s_num) if str(s_num).isdigit() else 0,
            "plot": plot,
            "genre": _join_names(tvshow_details.get("genres")),
            "rating": tvshow_details.get("vote_average") or 0,
            "votes": str(tvshow_details.get("vote_count") or ""),
            "mpaa": _get_cert(tvshow_details, cfg),
            "mediatype": "season",
        },
    )
    li.setArt({"icon": "DefaultVideo.png", "thumb": poster, "poster": poster, "fanart": backdrop})
    li.setProperty("TotalEpisodes", str(ep_count))
    li.setProperty("WatchedEpisodes", str(wat_num) if wat_num > 0 else "")
    li.setProperty("UnWatchedEpisodes", str(max(0, ep_count - wat_num)) if (ep_count > 0 and wat_num > 0) else "")
    li.setProperty("rating_str", "{:.1f}".format(float(tvshow_details.get("vote_average") or 0)) if tvshow_details.get("vote_average") else "")
    li.setProperty("id", str(tvshow_details.get("id") or ""))
    li.setProperty("tmdb_id", str(tvshow_details.get("id") or ""))
    li.setProperty("call", "tv")
    li.setProperty("call_season", s_num)
    li.setProperty("is_watched", "true" if playcount > 0 else "")
    return li


def _make_episode_item(ep, tvshow_details, season_num, cfg=None, plot_override=None, name_override=None, tmdbh_row=None):
    cfg = cfg or _get_tmdbh_settings()
    still = _tmdbh_image_url(ep.get("still_path"), "thumb", cfg) or _tmdbh_image_url(tvshow_details.get("backdrop_path"), "thumb", cfg)
    backdrop = _tmdbh_image_url(tvshow_details.get("backdrop_path"), "fanart", cfg)
    ep_num = int(ep.get("episode_number") or 0)
    s_num = int(season_num or ep.get("season_number") or 0)
    ep_name = name_override or ep.get("name") or ("Episodio %d" % ep_num)
    label = "%dx%02d · %s" % (s_num, ep_num, ep_name)
    air_date = ep.get("air_date") or ""
    runtime = int(ep.get("runtime") or 0)
    plot = plot_override if plot_override is not None else (_clean_text(ep.get("overview")) or NO_TRANSLATION_PLOT)

    playcount, _, _ = _extract_tmdbh_watched(tmdbh_row)

    li = xbmcgui.ListItem(label=label)
    li.setInfo(
        "video",
        {
            "title": label,
            "tvshowtitle": _resolve_spanish_title(tvshow_details),
            "playcount": playcount,
            "premiered": air_date,
            "year": int(_date_year(air_date)) if _date_year(air_date).isdigit() else 0,
            "episode": ep_num,
            "season": s_num,
            "duration": runtime * 60 if runtime > 0 else 0,
            "plot": plot,
            "rating": ep.get("vote_average") or 0,
            "votes": str(ep.get("vote_count") or ""),
            "mediatype": "episode",
        },
    )
    li.setArt({"icon": "DefaultVideo.png", "thumb": still, "landscape": still, "fanart": backdrop})
    li.setProperty("rating_str", "{:.1f}".format(float(ep.get("vote_average") or 0)) if ep.get("vote_average") else "")
    li.setProperty("duration_min", "%d min" % runtime if runtime > 0 else "")
    li.setProperty("id", str(tvshow_details.get("id") or ""))
    li.setProperty("tmdb_id", str(tvshow_details.get("id") or ""))
    li.setProperty("season", str(s_num))
    li.setProperty("episode", str(ep_num))
    li.setProperty("call", "play_episode")
    li.setProperty("is_watched", "true" if playcount > 0 else "")
    return li


def _make_image_item(img, kind="thumb", cfg=None):
    cfg = cfg or _get_tmdbh_settings()
    path = img.get("file_path") or ""
    full = _tmdbh_image_url(path, kind, cfg)
    thumb = _tmdbh_image_url(path, "poster" if kind == "poster" else "thumb", cfg)
    li = xbmcgui.ListItem(label="%sx%s" % (img.get("width", ""), img.get("height", "")))
    li.setArt({"icon": "DefaultPicture.png", "thumb": thumb, "poster": full, "fanart": full})
    li.setProperty("full_url", full)
    li.setProperty("call", "image")
    return li


def _make_credit_item(person, label2="", cfg=None):
    cfg = cfg or _get_tmdbh_settings()
    thumb = _tmdbh_image_url(person.get("profile_path"), "profile", cfg)
    li = xbmcgui.ListItem(label=person.get("name") or "")
    li.setLabel2(label2 or "")
    li.setProperty("role", label2 or "")
    li.setProperty("id", str(person.get("id") or ""))
    li.setProperty("tmdb_id", str(person.get("id") or ""))
    li.setProperty("call", "person")
    li.setArt({"icon": "DefaultActor.png", "thumb": thumb, "poster": thumb})
    return li


def _make_yt_item(vid):
    key = str(vid.get("key") or "")
    thumb = "https://img.youtube.com/vi/%s/hqdefault.jpg" % key
    li = xbmcgui.ListItem(label=vid.get("name") or "Tráiler")
    li.setLabel2(vid.get("type") or "")
    li.setProperty("role", vid.get("type") or "YouTube")
    li.setProperty("ytid", key)
    li.setProperty("call", "youtube")
    li.setArt({"icon": "DefaultVideo.png", "thumb": thumb, "landscape": thumb})
    return li


def _sort_credits(items, date_key):
    return sorted(items or [], key=lambda x: str(x.get(date_key) or "0000-00-00"), reverse=True)


def _index_credit_lists(credit_obj):
    out_m = {}
    out_t = {}
    for m in ((credit_obj or {}).get("movie_credits") or {}).get("cast") or []:
        if m.get("id") and m["id"] not in out_m:
            out_m[m["id"]] = m
    for t in ((credit_obj or {}).get("tv_credits") or {}).get("cast") or []:
        if t.get("id") and t["id"] not in out_t:
            out_t[t["id"]] = t
    return out_m, out_t


def _has_cached_bundle(call_type, tmdb_id, season=""):
    cfg = _get_tmdbh_settings()
    sig = cfg["cache_sig"]
    if call_type == "person":
        return _cache_get("person_v2_%s_%s" % (tmdb_id, sig)) is not None
    if call_type == "tv" and season:
        return _cache_get("season_v2_%s_%s_%s" % (tmdb_id, season, sig)) is not None
    return _cache_get("%s_v2_%s_%s" % (call_type, tmdb_id, sig)) is not None


def _stream_container_chunks(dialog, cid, raw_list, make_fn, mon, chunk_size=_PROGRESSIVE_CHUNK_SIZE):
    """Agrega elementos restantes a un contenedor de Kodi en lotes progresivos sin congelar la UI."""
    if not raw_list:
        return True
    try:
        ctrl = dialog.getControl(cid)
    except Exception:
        return True
    pos = int(dialog._streamed_offsets.get(cid, 0) or 0)
    total = len(raw_list)
    while pos < total:
        if mon.abortRequested() or not dialog._dialog_open:
            return False
        end = min(total, pos + chunk_size)
        batch = [make_fn(x) for x in raw_list[pos:end]]
        if mon.abortRequested() or not dialog._dialog_open:
            return False
        if batch:
            try:
                ctrl.addItems(batch)
            except Exception:
                return False
        pos = end
        dialog._streamed_offsets[cid] = pos
        if pos < total and mon.waitForAbort(0.015):
            return False
    return True


def _enrich_rendered_container(dialog, cid, enrich_item_fn, mon):
    """Enriquece en segundo plano los ListItems ya visibles dentro del contenedor sin recargarlo."""
    try:
        ctrl = dialog.getControl(cid)
        total = ctrl.size()
    except Exception:
        return True
    for idx in range(total):
        if mon.abortRequested() or not dialog._dialog_open:
            return False
        try:
            li = ctrl.getListItem(idx)
            if li is not None:
                enrich_item_fn(idx, li)
        except Exception:
            pass
        if idx > 0 and (idx % 40) == 0 and mon.waitForAbort(0.005):
            return False
    return True


def _apply_video_enrichment_li(li, raw_item, is_tv, local_items, cfg, tmdbh_row=None, es_item=None, en_item=None):
    """Aplica metadatos tardíos (traducción es-ES, visto, biblioteca local y arte HD) sobre un ListItem vivo."""
    orig = raw_item.get("original_name" if is_tv else "original_title") or ""
    date_val = raw_item.get("first_air_date" if is_tv else "release_date") or ""
    if date_val in ("2999-01-01", "1900-01-01"):
        date_val = ""
    raw_title = _clean_text(raw_item.get("name" if is_tv else "title") or (es_item or {}).get("name" if is_tv else "title") or raw_item.get("original_name" if is_tv else "original_title"))
    cur_title = li.getLabel() or raw_title

    ext = raw_item.get("external_ids") or {}
    imdb_id = raw_item.get("imdb_id") or ext.get("imdb_id") or ((tmdbh_row or {}).get("uniqueid") or {}).get("imdb") or ""
    tvdb_id = ext.get("tvdb_id") or ((tmdbh_row or {}).get("uniqueid") or {}).get("tvdb") or ""
    local = _check_local_db(local_items, cur_title, orig, date_val, (tvdb_id or imdb_id) if is_tv else imdb_id)

    info_upd = {}
    if cur_title != raw_title and raw_title:
        li.setLabel(raw_title)
        info_upd["title"] = raw_title
    if es_item or en_item:
        new_plot = _resolve_spanish_triplet(raw_item.get("overview"), (es_item or {}).get("overview"), (en_item or {}).get("overview"), NO_TRANSLATION_PLOT)
        if new_plot and new_plot != NO_TRANSLATION_PLOT:
            info_upd["plot"] = new_plot

    th_pc, th_wat, th_tot = _extract_tmdbh_watched(tmdbh_row)
    playcount = local["playcount"] or th_pc
    if is_tv:
        tot_str = li.getProperty("TotalEpisodes") or ""
        tot_eps = int(raw_item.get("number_of_episodes") or local["episodes"] or th_tot or (int(tot_str) if str(tot_str).isdigit() else 0) or 0)
        wat_str = local["watchedepisodes"] or th_wat
        wat_num = int(wat_str) if str(wat_str).isdigit() else 0
        if wat_num > 0 and tot_eps > 0 and wat_num >= tot_eps:
            playcount = max(playcount, 1)
        if tot_eps > 0:
            li.setProperty("TotalEpisodes", str(tot_eps))
        if wat_num > 0:
            li.setProperty("WatchedEpisodes", str(wat_num))
            if tot_eps > 0:
                li.setProperty("UnWatchedEpisodes", str(max(0, tot_eps - wat_num)))
        if tvdb_id and not li.getProperty("tvdb_id"):
            li.setProperty("tvdb_id", str(tvdb_id))
    else:
        if local.get("file"):
            li.setProperty("file", local["file"])

    info_upd["playcount"] = playcount
    if local["dbid"] > 0:
        info_upd["dbid"] = local["dbid"]
    if imdb_id:
        info_upd["imdbnumber"] = imdb_id
        li.setProperty("imdb_id", str(imdb_id))
    li.setProperty("is_local", "true" if local["dbid"] > 0 else "")
    li.setProperty("is_watched", "true" if playcount > 0 else "")

    t_art = (tmdbh_row or {}).get("art") or {}
    if t_art:
        art_upd = {}
        p_art = _normalize_tmdbh_url(t_art.get("poster") or t_art.get("thumb") or "", "poster", cfg)
        f_art = _normalize_tmdbh_url(t_art.get("fanart") or "", "fanart", cfg)
        c_art = _normalize_tmdbh_url(t_art.get("clearlogo") or "", "logo", cfg)
        if p_art:
            art_upd["thumb"] = p_art
            art_upd["poster"] = p_art
        if f_art:
            art_upd["fanart"] = f_art
        if c_art:
            art_upd["clearlogo"] = c_art
        if art_upd:
            li.setArt(art_upd)
    if info_upd:
        li.setInfo("video", info_upd)


def _fetch_person_progressive(tmdb_id):
    cfg = _get_tmdbh_settings()
    sig = cfg["cache_sig"]
    cache_key = "person_v2_%s_%s" % (tmdb_id, sig)
    cached = _cache_get(cache_key)

    if cached:
        details = cached.get("details")
        es_data = cached.get("es_data") or {}
        en_data = cached.get("en_data") or {}
        tmdbh_det = cached.get("tmdbh_det") or {}
        tmdbh_m_dir = cached.get("tmdbh_m_dir") or []
        tmdbh_t_dir = cached.get("tmdbh_t_dir") or []
        from_cache = True
    else:
        details = _tmdb_query(
            "person",
            tmdb_id,
            params={"append_to_response": "translations,movie_credits,tv_credits,images"},
            language_override="es-MX",
        )
        es_data, en_data, tmdbh_det = {}, {}, {}
        tmdbh_m_dir, tmdbh_t_dir = [], []
        from_cache = False

    if not details:
        return None

    es_m_idx, es_t_idx = _index_credit_lists(es_data)
    en_m_idx, en_t_idx = _index_credit_lists(en_data)
    th_m_map = _merge_tmdbh_art(tmdbh_m_dir)
    th_t_map = _merge_tmdbh_art(tmdbh_t_dir)

    movies_raw = []
    seen_m = set()
    hero_fanart = ""
    best_pop = -1.0
    for m in _sort_credits((details.get("movie_credits") or {}).get("cast"), "release_date"):
        mid = m.get("id")
        if not mid or mid in seen_m:
            continue
        if cfg["hide_unaired_movies"] and _is_unaired(m.get("release_date")):
            continue
        seen_m.add(mid)
        if m.get("backdrop_path") and float(m.get("popularity") or 0) > best_pop:
            best_pop = float(m.get("popularity") or 0)
            hero_fanart = _tmdbh_image_url(m["backdrop_path"], "fanart", cfg)
        movies_raw.append(m)

    tv_raw = []
    seen_t = set()
    for t in _sort_credits((details.get("tv_credits") or {}).get("cast"), "first_air_date"):
        tid = t.get("id")
        if not tid or tid in seen_t:
            continue
        gids = t.get("genre_ids") or []
        if 10763 in gids or 10764 in gids or 10767 in gids:
            continue
        seen_t.add(tid)
        if t.get("backdrop_path") and float(t.get("popularity") or 0) > best_pop:
            best_pop = float(t.get("popularity") or 0)
            hero_fanart = _tmdbh_image_url(t["backdrop_path"], "fanart", cfg)
        tv_raw.append(t)

    images_raw = list((details.get("images") or {}).get("profiles") or [])

    def build_movie_li(m, local_movies=None, e_map=None, n_map=None, t_map=None):
        mid = m.get("id")
        es_m = (e_map if e_map is not None else es_m_idx).get(mid) or {}
        en_m = (n_map if n_map is not None else en_m_idx).get(mid) or {}
        th_m = (t_map if t_map is not None else th_m_map).get(str(mid))
        plot_str = _resolve_spanish_triplet(m.get("overview"), es_m.get("overview"), en_m.get("overview"), NO_TRANSLATION_PLOT)
        title_str = _clean_text(m.get("title") or es_m.get("title") or m.get("original_title"))
        li, _ = _make_movie_item(m, local_movies, cfg=cfg, tmdbh_row=th_m, plot_override=plot_str, title_override=title_str)
        return li

    def build_tv_li(t, local_shows=None, e_map=None, n_map=None, t_map=None):
        tid = t.get("id")
        es_t = (e_map if e_map is not None else es_t_idx).get(tid) or {}
        en_t = (n_map if n_map is not None else en_t_idx).get(tid) or {}
        th_t = (t_map if t_map is not None else th_t_map).get(str(tid))
        plot_str = _resolve_spanish_triplet(t.get("overview"), es_t.get("overview"), en_t.get("overview"), NO_TRANSLATION_PLOT)
        title_str = _clean_text(t.get("name") or es_t.get("name") or t.get("original_name"))
        li, _ = _make_tvshow_item(t, local_shows, cfg=cfg, tmdbh_row=th_t, plot_override=plot_str, title_override=title_str)
        return li

    init_movies = [build_movie_li(m) for m in movies_raw[:_INITIAL_CAROUSEL_COUNT]]
    init_tvshows = [build_tv_li(t) for t in tv_raw[:_INITIAL_CAROUSEL_COUNT]]
    init_images = [_make_image_item(img, kind="profile", cfg=cfg) for img in images_raw[:_INITIAL_CAROUSEL_COUNT]]
    person_li = [_make_person_item(details, 0, 0, hero_fanart=hero_fanart, cfg=cfg, tmdbh_det=tmdbh_det)]

    return {
        "person": person_li,
        "movies": init_movies,
        "tvshows": init_tvshows,
        "images": init_images,
        "details": details,
        "es_data": es_data,
        "en_data": en_data,
        "tmdbh_det": tmdbh_det,
        "tmdbh_m_dir": tmdbh_m_dir,
        "tmdbh_t_dir": tmdbh_t_dir,
        "es_m_idx": es_m_idx,
        "es_t_idx": es_t_idx,
        "en_m_idx": en_m_idx,
        "en_t_idx": en_t_idx,
        "th_m_map": th_m_map,
        "th_t_map": th_t_map,
        "movies_raw": movies_raw,
        "tv_raw": tv_raw,
        "images_raw": images_raw,
        "hero_fanart": hero_fanart,
        "cfg": cfg,
        "cache_key": cache_key,
        "from_cache": from_cache,
        "build_movie_li": build_movie_li,
        "build_tv_li": build_tv_li,
    }


def _fetch_video_progressive(call_type, tmdb_id):
    cfg = _get_tmdbh_settings()
    sig = cfg["cache_sig"]
    cache_key = "%s_v2_%s_%s" % (call_type, tmdb_id, sig)
    cached = _cache_get(cache_key)

    if cached:
        details = cached.get("details")
        es_data = cached.get("es_data") or {}
        en_data = cached.get("en_data") or {}
        imgs = cached.get("imgs")
        th_det = cached.get("th_det") or {}
        th_sim = cached.get("th_sim") or []
        from_cache = True
    else:
        details = _tmdb_query(
            call_type,
            tmdb_id,
            params={"append_to_response": "release_dates,content_ratings,external_ids,credits,videos,translations,similar"},
            language_override="es-MX",
        )
        es_data, en_data, imgs, th_det, th_sim = {}, {}, None, {}, []
        from_cache = False

    if not details:
        return None

    if call_type == "movie":
        det_li, _ = _make_movie_item(details, None, full_info=True, cfg=cfg, tmdbh_row=th_det)
    else:
        det_li, _ = _make_tvshow_item(details, None, full_info=True, cfg=cfg, tmdbh_row=th_det)

    credits_obj = details.get("credits") or {}
    cast_raw = list(credits_obj.get("cast") or [])

    crew_raw = []
    crew_seen = set()
    for cr in (details.get("created_by") or []):
        if cr.get("id") and cr["id"] not in crew_seen:
            crew_seen.add(cr["id"])
            crew_raw.append((cr, "Creador"))
    wanted_jobs = {"Director", "Producer", "Screenplay", "Writer", "Original Music Composer", "Executive Producer"}
    for cr in (credits_obj.get("crew") or []):
        cid = cr.get("id")
        if cid and cr.get("job") in wanted_jobs and cid not in crew_seen:
            crew_seen.add(cid)
            crew_raw.append((cr, cr.get("job") or ""))

    date_key = "release_date" if call_type == "movie" else "first_air_date"
    sim_raw = _sort_credits((details.get("similar") or {}).get("results") or [], date_key)
    es_sim_map = {s.get("id"): s for s in ((es_data.get("similar") or {}).get("results") or []) if s.get("id")}
    en_sim_map = {s.get("id"): s for s in ((en_data.get("similar") or {}).get("results") or []) if s.get("id")}
    th_sim_map = _merge_tmdbh_art(th_sim)

    def build_sim_li(s, local_items=None, e_map=None, n_map=None, t_map=None):
        sid = s.get("id")
        es_s = (e_map if e_map is not None else es_sim_map).get(sid) or {}
        en_s = (n_map if n_map is not None else en_sim_map).get(sid) or {}
        th_s = (t_map if t_map is not None else th_sim_map).get(str(sid))
        s_plot = _resolve_spanish_triplet(s.get("overview"), es_s.get("overview"), en_s.get("overview"), NO_TRANSLATION_PLOT)
        if call_type == "movie":
            s_title = _clean_text(s.get("title") or es_s.get("title") or s.get("original_title"))
            li, _ = _make_movie_item(s, local_items, cfg=cfg, tmdbh_row=th_s, plot_override=s_plot, title_override=s_title)
        else:
            s_title = _clean_text(s.get("name") or es_s.get("name") or s.get("original_name"))
            li, _ = _make_tvshow_item(s, local_items, cfg=cfg, tmdbh_row=th_s, plot_override=s_plot, title_override=s_title)
        return li

    youtube = [
        _make_yt_item(v)
        for v in ((details.get("videos") or {}).get("results") or [])
        if v.get("site") == "YouTube" and v.get("key")
    ]

    seasons_raw = []
    if call_type == "tv":
        for sn in (details.get("seasons") or []):
            if sn.get("season_number") == 0 and not cfg["seasons_specials"]:
                continue
            seasons_raw.append(sn)
    init_seasons = [_make_season_item(sn, details, cfg=cfg, plot_override=_clean_text(sn.get("overview")) or NO_TRANSLATION_PLOT) for sn in seasons_raw[:_INITIAL_CAROUSEL_COUNT]]

    backdrops_raw = list((imgs or {}).get("backdrops") or [])
    posters_raw = list((imgs or {}).get("posters") or [])

    return {
        "details": [det_li],
        "cast": [_make_credit_item(c, c.get("character") or "", cfg=cfg) for c in cast_raw[:20]],
        "similar": [build_sim_li(s) for s in sim_raw[:_INITIAL_CAROUSEL_COUNT]],
        "youtube": youtube,
        "backdrops": [_make_image_item(i, kind="fanart", cfg=cfg) for i in backdrops_raw[:_INITIAL_CAROUSEL_COUNT]],
        "crew": [_make_credit_item(cr, job, cfg=cfg) for cr, job in crew_raw[:_INITIAL_CAROUSEL_COUNT]],
        "collection": [],
        "seasons": init_seasons,
        "posters": [_make_image_item(i, kind="poster", cfg=cfg) for i in posters_raw[:_INITIAL_CAROUSEL_COUNT]],
        "details_raw": details,
        "es_data": es_data,
        "en_data": en_data,
        "imgs": imgs,
        "th_det": th_det,
        "th_sim": th_sim,
        "cast_raw": cast_raw,
        "crew_raw": crew_raw,
        "sim_raw": sim_raw,
        "seasons_raw": seasons_raw,
        "backdrops_raw": backdrops_raw,
        "posters_raw": posters_raw,
        "es_sim_map": es_sim_map,
        "en_sim_map": en_sim_map,
        "th_sim_map": th_sim_map,
        "cfg": cfg,
        "cache_key": cache_key,
        "from_cache": from_cache,
        "build_sim_li": build_sim_li,
    }


def _fetch_season_progressive(tmdb_id, season_num):
    cfg = _get_tmdbh_settings()
    sig = cfg["cache_sig"]
    s_key = "season_v2_%s_%s_%s" % (tmdb_id, season_num, sig)
    cached = _cache_get(s_key)

    if cached:
        s_details = cached.get("s_details")
        s_es = cached.get("s_es") or {}
        s_en = cached.get("s_en") or {}
        tv_details = cached.get("tv_details") or {}
        imgs = cached.get("imgs")
        from_cache = True
    else:
        tv_cached = _cache_get("tv_v2_%s_%s" % (tmdb_id, sig))
        if tv_cached and tv_cached.get("details"):
            s_details = _tmdb_query(
                "tv",
                tmdb_id,
                get="season",
                get2=season_num,
                params={"append_to_response": "credits,translations"},
                language_override="es-MX",
            )
            tv_details = tv_cached.get("details") or {"id": tmdb_id, "name": ""}
        else:
            with ThreadPoolExecutor(max_workers=2) as ex:
                fs_mx = ex.submit(
                    _tmdb_query,
                    "tv",
                    tmdb_id,
                    get="season",
                    get2=season_num,
                    params={"append_to_response": "credits,translations"},
                    language_override="es-MX",
                )
                ftv = ex.submit(
                    _tmdb_query,
                    "tv",
                    tmdb_id,
                    params={"append_to_response": "release_dates,content_ratings,external_ids,translations"},
                    language_override="es-MX",
                )
                s_details = fs_mx.result()
                tv_details = ftv.result() or {"id": tmdb_id, "name": ""}
        s_es, s_en, imgs = {}, {}, None
        from_cache = False

    if not s_details:
        return None

    es_ep_map = {e.get("episode_number"): e for e in (s_es.get("episodes") or [])}
    en_ep_map = {e.get("episode_number"): e for e in (s_en.get("episodes") or [])}

    s_plot = _pick_spanish_from_translations(s_details, "overview", fallback_empty="")
    if s_plot in ("", NO_TRANSLATION_PLOT):
        s_plot = _resolve_spanish_triplet(s_details.get("overview"), s_es.get("overview"), s_en.get("overview"), "")
    if not s_plot:
        s_plot = _pick_spanish_from_translations(tv_details, "overview", fallback_empty=NO_TRANSLATION_PLOT)

    det_li = _make_season_item(s_details, tv_details, full_info=True, cfg=cfg, plot_override=s_plot)
    cast_raw = list((s_details.get("credits") or {}).get("cast") or [])

    episodes_raw = [
        ep
        for ep in (s_details.get("episodes") or [])
        if not (cfg["hide_unaired_episodes"] and _is_unaired(ep.get("air_date")))
    ]

    def build_ep_li(ep, e_map=None, n_map=None, t_map=None):
        eno = ep.get("episode_number")
        ep_es = (e_map if e_map is not None else es_ep_map).get(eno) or {}
        ep_en = (n_map if n_map is not None else en_ep_map).get(eno) or {}
        ep_plot = _resolve_spanish_triplet(ep.get("overview"), ep_es.get("overview"), ep_en.get("overview"), NO_TRANSLATION_PLOT)
        ep_name = _clean_text(ep.get("name") or ep_es.get("name"))
        th_row = (t_map or {}).get(str(eno)) if t_map else None
        return _make_episode_item(ep, tv_details, season_num, cfg=cfg, plot_override=ep_plot, name_override=ep_name, tmdbh_row=th_row)

    guest_seen = {c.get("id") for c in cast_raw}
    guests_raw = []
    for ep in (s_details.get("episodes") or []):
        for g in (ep.get("guest_stars") or []):
            gid = g.get("id")
            if gid and gid not in guest_seen:
                guest_seen.add(gid)
                guests_raw.append(g)

    posters_raw = list((imgs or {}).get("posters") or [])

    return {
        "details": [det_li],
        "cast": [_make_credit_item(c, c.get("character") or "", cfg=cfg) for c in cast_raw[:20]],
        "episodes": [build_ep_li(ep) for ep in episodes_raw[:_INITIAL_CAROUSEL_COUNT]],
        "gueststars": [_make_credit_item(g, g.get("character") or "", cfg=cfg) for g in guests_raw[:_INITIAL_CAROUSEL_COUNT]],
        "posters": [_make_image_item(i, kind="poster", cfg=cfg) for i in posters_raw[:_INITIAL_CAROUSEL_COUNT]],
        "s_details": s_details,
        "s_es": s_es,
        "s_en": s_en,
        "tv_details": tv_details,
        "imgs": imgs,
        "cast_raw": cast_raw,
        "episodes_raw": episodes_raw,
        "guests_raw": guests_raw,
        "posters_raw": posters_raw,
        "es_ep_map": es_ep_map,
        "en_ep_map": en_ep_map,
        "cfg": cfg,
        "cache_key": s_key,
        "from_cache": from_cache,
        "build_ep_li": build_ep_li,
    }


def _open_trakt_options(tmdb_type, tmdb_id, season=""):
    if not tmdb_id:
        return False
    args = "sync_trakt,tmdb_type=%s,tmdb_id=%s" % (tmdb_type, tmdb_id)
    if season:
        args += ",season=%s" % season
    xbmc.executebuiltin("RunScript(plugin.video.themoviedb.helper,%s)" % args)
    return True


def _open_tmdbh_series(tmdb_id, season=""):
    if not tmdb_id:
        return
    xbmc.executebuiltin("Dialog.Close(all,true)")
    xbmc.sleep(180)
    if season:
        url = "plugin://plugin.video.themoviedb.helper/?info=episodes&tmdb_type=tv&tmdb_id=%s&season=%s" % (tmdb_id, season)
    else:
        url = "plugin://plugin.video.themoviedb.helper/?info=seasons&tmdb_type=tv&tmdb_id=%s" % tmdb_id
    xbmc.executebuiltin('ActivateWindow(Videos,"%s",return)' % url)


def _launch_direct_playback(play_type, tmdb_id, season="", episode="", local_file="", title=""):
    xbmc.executebuiltin("Dialog.Close(all,true)")
    xbmc.sleep(180)
    if local_file and xbmcvfs.exists(local_file):
        xbmc.Player().play(local_file)
        return
    if play_type == "movie":
        url = "plugin://plugin.video.themoviedb.helper/?info=play&tmdb_type=movie&tmdb_id=%s" % tmdb_id
    else:
        url = "plugin://plugin.video.themoviedb.helper/?info=play&tmdb_type=episode&tmdb_id=%s&season=%s&episode=%s" % (
            tmdb_id,
            season or 1,
            episode or 1,
        )
    xbmc.executebuiltin('PlayMedia("%s")' % url)


class FullScreenImageDialog(xbmcgui.WindowXMLDialog):
    def __init__(self, *args, **kwargs):
        self.position = max(0, int(kwargs.get("position", 1)) - 1)
        self.items = []
        for url in kwargs.get("slideshow", []):
            li = xbmcgui.ListItem(label="")
            li.setArt({"icon": url, "thumb": url})
            self.items.append(li)

    def onInit(self):
        ctrl = self.getControl(1)
        ctrl.addItems(self.items)
        if 0 <= self.position < len(self.items):
            ctrl.selectItem(self.position)
        self.setFocusId(2)


def _open_image_gallery(window_obj, control_id):
    num = int(xbmc.getInfoLabel("Container(%s).NumItems" % control_id) or 0)
    if num <= 0:
        return
    slideshow = []
    for i in range(num):
        u = xbmc.getInfoLabel("Container(%s).ListItemAbsolute(%s).Property(full_url)" % (control_id, i))
        if not u:
            u = xbmc.getInfoLabel("Container(%s).ListItemAbsolute(%s).Art(poster)" % (control_id, i))
        if not u:
            u = xbmc.getInfoLabel("Container(%s).ListItemAbsolute(%s).Art(thumb)" % (control_id, i))
        if u:
            slideshow.append(u)
    if not slideshow:
        return
    pos = xbmc.getInfoLabel("Container(%s).CurrentItem" % control_id) or "1"
    dlg = FullScreenImageDialog(
        "script-fentastic-embuary-image.xml",
        _get_skin_path(),
        "Default",
        "1080i",
        slideshow=slideshow,
        position=pos,
    )
    dlg.doModal()
    del dlg


class PersonInfoDialog(xbmcgui.WindowXMLDialog):
    def __init__(self, *args, **kwargs):
        self.first_load = True
        self._dialog_open = False
        self._bg_complete = False
        self._bg_active = False
        self._bg_enriched = False
        self._bg_lock = threading.Lock()
        self._streamed_offsets = {}
        self.action = {}
        self.tmdb_id = kwargs["tmdb_id"]
        self.bundle = kwargs["bundle"]

    def close(self):
        self._dialog_open = False
        super().close()

    def _start_progressive_loader(self):
        with self._bg_lock:
            if self._bg_complete or self._bg_active or not self.bundle:
                return
            self._bg_active = True

        def _worker():
            mon = xbmc.Monitor()
            b = self.bundle
            if not b:
                return
            cfg = b["cfg"]
            ex = None
            try:
                # 1. Transmitir lotes restantes de forma inmediata sin bloquear apertura ni scroll
                ok = _stream_container_chunks(self, 10052, b["movies_raw"], lambda m: b["build_movie_li"](m), mon)
                if ok:
                    ok = _stream_container_chunks(self, 10053, b["tv_raw"], lambda t: b["build_tv_li"](t), mon)
                if ok:
                    ok = _stream_container_chunks(self, 10054, b["images_raw"], lambda img: _make_image_item(img, kind="profile", cfg=cfg), mon)
                if not ok or mon.abortRequested() or not self._dialog_open:
                    return

                # Pequeña pausa de cortesía: si el usuario saltó rápido a otra pantalla, no lanzar consultas pesadas
                if mon.waitForAbort(0.08) or not self._dialog_open:
                    return

                ex = ThreadPoolExecutor(max_workers=4)
                f_loc = ex.submit(_get_local_media_cached)
                f_th_m = ex.submit(_tmdbh_directory, "stars_in_movies", "person", self.tmdb_id)
                f_th_t = ex.submit(_tmdbh_directory, "stars_in_tvshows", "person", self.tmdb_id)
                if b.get("from_cache"):
                    f_es = f_en = f_th_det = None
                else:
                    f_es = ex.submit(_tmdb_query, "person", self.tmdb_id, params={"append_to_response": "movie_credits,tv_credits"}, language_override="es-ES")
                    f_en = ex.submit(_tmdb_query, "person", self.tmdb_id, params={"append_to_response": "movie_credits,tv_credits"}, language_override="en-US")
                    f_th_det = ex.submit(_tmdbh_directory, "details", "person", self.tmdb_id)

                while not (f_loc.done() and f_th_m.done() and f_th_t.done() and (not f_es or f_es.done()) and (not f_en or f_en.done()) and (not f_th_det or f_th_det.done())):
                    if mon.abortRequested() or not self._dialog_open or mon.waitForAbort(0.05):
                        return

                local_media = f_loc.result() or {"movies": {}, "shows": {}}
                if not b.get("from_cache"):
                    es_data = (f_es.result() if f_es else None) or {}
                    en_data = (f_en.result() if f_en else None) or {}
                    th_det_list = (f_th_det.result() if f_th_det else None) or []
                    tmdbh_det = th_det_list[0] if th_det_list else {}
                    tmdbh_m_dir = f_th_m.result() or []
                    tmdbh_t_dir = f_th_t.result() or []
                    b["es_data"] = es_data
                    b["en_data"] = en_data
                    b["tmdbh_det"] = tmdbh_det
                    b["tmdbh_m_dir"] = tmdbh_m_dir
                    b["tmdbh_t_dir"] = tmdbh_t_dir
                    b["es_m_idx"], b["es_t_idx"] = _index_credit_lists(es_data)
                    b["en_m_idx"], b["en_t_idx"] = _index_credit_lists(en_data)
                    b["from_cache"] = True
                    if b.get("details"):
                        _cache_set(
                            b["cache_key"],
                            {
                                "details": b["details"],
                                "es_data": es_data,
                                "en_data": en_data,
                                "tmdbh_det": tmdbh_det,
                                "tmdbh_m_dir": tmdbh_m_dir,
                                "tmdbh_t_dir": tmdbh_t_dir,
                            },
                        )
                else:
                    tmdbh_m_dir = f_th_m.result() or b.get("tmdbh_m_dir") or []
                    tmdbh_t_dir = f_th_t.result() or b.get("tmdbh_t_dir") or []
                    tmdbh_det = b.get("tmdbh_det") or {}

                b["th_m_map"] = _merge_tmdbh_art(tmdbh_m_dir)
                b["th_t_map"] = _merge_tmdbh_art(tmdbh_t_dir)

                if mon.abortRequested() or not self._dialog_open:
                    return

                # Enriquecer en sitio biblioteca local, visto, traducciones es-ES y arte HD
                m_raw = b["movies_raw"]
                t_raw = b["tv_raw"]
                es_m_idx, es_t_idx = b["es_m_idx"], b["es_t_idx"]
                en_m_idx, en_t_idx = b["en_m_idx"], b["en_t_idx"]
                th_m_map, th_t_map = b["th_m_map"], b["th_t_map"]
                loc_m = local_media.get("movies") or {}
                loc_t = local_media.get("shows") or {}

                def _enrich_m(idx, li):
                    if idx < len(m_raw):
                        m = m_raw[idx]
                        mid = m.get("id")
                        _apply_video_enrichment_li(li, m, False, loc_m, cfg, tmdbh_row=th_m_map.get(str(mid)), es_item=es_m_idx.get(mid), en_item=en_m_idx.get(mid))

                def _enrich_t(idx, li):
                    if idx < len(t_raw):
                        t = t_raw[idx]
                        tid = t.get("id")
                        _apply_video_enrichment_li(li, t, True, loc_t, cfg, tmdbh_row=th_t_map.get(str(tid)), es_item=es_t_idx.get(tid), en_item=en_t_idx.get(tid))

                if not _enrich_rendered_container(self, 10052, _enrich_m, mon):
                    return
                if not _enrich_rendered_container(self, 10053, _enrich_t, mon):
                    return

                try:
                    p_ctrl = self.getControl(10051)
                    if p_ctrl.size() > 0:
                        pli = p_ctrl.getListItem(0)
                        local_m_cnt = sum(1 for idx in range(self.getControl(10052).size()) if self.getControl(10052).getListItem(idx).getProperty("is_local") == "true")
                        local_t_cnt = sum(1 for idx in range(self.getControl(10053).size()) if self.getControl(10053).getListItem(idx).getProperty("is_local") == "true")
                        pli.setProperty("LocalMovies", str(local_m_cnt))
                        pli.setProperty("LocalTVShows", str(local_t_cnt))
                        pli.setProperty("LocalMedia", str(local_m_cnt + local_t_cnt))
                        if not (b["details"].get("profile_path")) and tmdbh_det:
                            fb_thumb = _normalize_tmdbh_url((tmdbh_det.get("art") or {}).get("thumb") or tmdbh_det.get("thumbnail") or "", "profile", cfg)
                            if fb_thumb:
                                pli.setArt({"thumb": fb_thumb, "poster": fb_thumb})
                except Exception:
                    pass

                self._bg_complete = True
                self.bundle = None
            finally:
                if ex is not None:
                    try:
                        ex.shutdown(wait=False)
                    except Exception:
                        pass
                with self._bg_lock:
                    self._bg_active = False

        threading.Thread(target=_worker, daemon=True).start()

    def onInit(self):
        self._dialog_open = True
        xbmc.executebuiltin("ClearProperty(fentastic.embuary_nextcall,home)")
        if self.first_load:
            self.first_load = False
            mapping = (
                (10051, self.bundle["person"]),
                (10052, self.bundle["movies"]),
                (10053, self.bundle["tvshows"]),
                (10054, self.bundle["images"]),
            )
            for cid, items in mapping:
                try:
                    self.getControl(cid).addItems(items)
                    self._streamed_offsets[cid] = len(items)
                except Exception:
                    pass
        self._start_progressive_loader()

    def onAction(self, action):
        aid = action.getId()
        if aid in (ACTION_PREVIOUS_MENU, ACTION_NAV_BACK, ACTION_PARENT_DIR):
            self.action = {"call": "back" if aid in (ACTION_NAV_BACK, ACTION_PARENT_DIR) else "close"}
            self.close()
        elif aid == ACTION_PLAYER_PLAY:
            fid = self.getFocusId()
            if fid in (10052, 10053):
                c_call = xbmc.getInfoLabel("Container(%s).ListItem.Property(call)" % fid)
                c_id = xbmc.getInfoLabel("Container(%s).ListItem.Property(id)" % fid)
                c_file = xbmc.getInfoLabel("Container(%s).ListItem.Property(file)" % fid)
                if c_call in ("movie", "tv") and c_id:
                    self.action = {
                        "call": "play_direct",
                        "play_type": "movie" if c_call == "movie" else "episode",
                        "id": c_id,
                        "file": c_file,
                    }
                    self.close()

    def onClick(self, control_id):
        if control_id == 9001:
            title = xbmc.getInfoLabel("Container(10051).ListItem.Label")
            bio = xbmc.getInfoLabel("Container(10051).ListItem.Property(biography)")
            if bio:
                w = xbmcgui.Window(10000)
                w.setProperty("TextViewer_Header", title)
                w.setProperty("TextViewer_Text", bio)
                xbmc.executebuiltin("ActivateWindow(1102)")
            return
        if control_id == 9002:
            self.action = {"call": "close"}
            self.close()
            return

        next_id = xbmc.getInfoLabel("Container(%s).ListItem.Property(id)" % control_id)
        next_call = xbmc.getInfoLabel("Container(%s).ListItem.Property(call)" % control_id)
        if next_call in ("person", "movie", "tv") and next_id:
            xbmc.executebuiltin("SetProperty(fentastic.embuary_nextcall,true,home)")
            self.action = {"id": next_id, "call": next_call, "season": ""}
            self.close()
        elif next_call == "image":
            _open_image_gallery(self, control_id)


class VideoInfoDialog(xbmcgui.WindowXMLDialog):
    def __init__(self, *args, **kwargs):
        self.first_load = True
        self.watched_dirty = False
        self._dialog_open = False
        self._bg_complete = False
        self._bg_active = False
        self._bg_lock = threading.Lock()
        self._streamed_offsets = {}
        self._refresh_gen = 0
        self.action = {}
        self.tmdb_id = kwargs["tmdb_id"]
        self.call_type = kwargs["call_type"]
        self.season = kwargs.get("season", "")
        self.bundle = kwargs["bundle"]

    def close(self):
        self._dialog_open = False
        super().close()

    def _start_progressive_loader(self):
        with self._bg_lock:
            if self._bg_complete or self._bg_active or not self.bundle:
                return
            self._bg_active = True

        def _worker():
            mon = xbmc.Monitor()
            b = self.bundle
            if not b:
                return
            cfg = b["cfg"]
            try:
                if self.season:
                    self._run_season_progressive(mon, b, cfg)
                else:
                    self._run_video_progressive(mon, b, cfg)
            finally:
                with self._bg_lock:
                    self._bg_active = False

        threading.Thread(target=_worker, daemon=True).start()

    def _run_season_progressive(self, mon, b, cfg):
        s_details = b["s_details"]
        tv_details = b["tv_details"]
        ex = None
        try:
            ok = _stream_container_chunks(self, 10052, b["cast_raw"], lambda c: _make_credit_item(c, c.get("character") or "", cfg=cfg), mon)
            if ok:
                ok = _stream_container_chunks(self, 10056, b["episodes_raw"], lambda ep: b["build_ep_li"](ep), mon)
            if ok:
                ok = _stream_container_chunks(self, 10057, b["guests_raw"], lambda g: _make_credit_item(g, g.get("character") or "", cfg=cfg), mon)
            if ok and b["posters_raw"]:
                ok = _stream_container_chunks(self, 10059, b["posters_raw"], lambda i: _make_image_item(i, kind="poster", cfg=cfg), mon)
            if not ok or mon.abortRequested() or not self._dialog_open:
                return
            if mon.waitForAbort(0.08) or not self._dialog_open:
                return

            ex = ThreadPoolExecutor(max_workers=4)
            f_th_sn = ex.submit(_tmdbh_directory, "seasons", "tv", self.tmdb_id)
            f_th_ep = ex.submit(_tmdbh_directory, "episodes", "tv", self.tmdb_id, season=self.season)
            if b.get("from_cache"):
                f_es = f_en = f_img = None
            else:
                f_es = ex.submit(_tmdb_query, "tv", self.tmdb_id, get="season", get2=self.season, language_override="es-ES")
                f_en = ex.submit(_tmdb_query, "tv", self.tmdb_id, get="season", get2=self.season, language_override="en-US")
                f_img = ex.submit(_tmdb_query, "tv", self.tmdb_id, get="season", get2=self.season, get3="images")

            while not (f_th_sn.done() and f_th_ep.done() and (not f_es or f_es.done()) and (not f_en or f_en.done()) and (not f_img or f_img.done())):
                if mon.abortRequested() or not self._dialog_open or mon.waitForAbort(0.05):
                    return

            if not b.get("from_cache"):
                s_es = (f_es.result() if f_es else None) or {}
                s_en = (f_en.result() if f_en else None) or {}
                imgs = f_img.result() if f_img else None
                b["s_es"] = s_es
                b["s_en"] = s_en
                b["imgs"] = imgs
                b["es_ep_map"] = {e.get("episode_number"): e for e in (s_es.get("episodes") or [])}
                b["en_ep_map"] = {e.get("episode_number"): e for e in (s_en.get("episodes") or [])}
                b["posters_raw"] = list((imgs or {}).get("posters") or [])
                b["from_cache"] = True
                _cache_set(b["cache_key"], {"s_details": s_details, "s_es": s_es, "s_en": s_en, "tv_details": tv_details, "imgs": imgs})
                if b["posters_raw"] and not _stream_container_chunks(self, 10059, b["posters_raw"], lambda i: _make_image_item(i, kind="poster", cfg=cfg), mon):
                    return

            th_seasons = f_th_sn.result() or []
            th_episodes = f_th_ep.result() or []
        finally:
            if ex is not None:
                try:
                    ex.shutdown(wait=False)
                except Exception:
                    pass

        if mon.abortRequested() or not self._dialog_open:
            return

        th_sn_row = next((r for r in th_seasons if str(r.get("season")) == str(self.season)), None)
        th_ep_map = {str(r.get("episode")): r for r in th_episodes if r.get("episode") is not None}
        es_ep_map, en_ep_map = b["es_ep_map"], b["en_ep_map"]
        eps_raw = b["episodes_raw"]

        try:
            det_ctrl = self.getControl(10051)
            if det_ctrl.size() > 0:
                dli = det_ctrl.getListItem(0)
                if th_sn_row:
                    tot_str = dli.getProperty("TotalEpisodes") or ""
                    tot_num = int(tot_str) if str(tot_str).isdigit() else 0
                    pc, wat_str, tot_row = _extract_tmdbh_watched(th_sn_row)
                    wat_num = int(wat_str) if str(wat_str).isdigit() else 0
                    air_ref = int(tot_row) if str(tot_row).isdigit() and int(tot_row) > 0 else tot_num
                    if wat_num > 0 and air_ref > 0 and wat_num >= air_ref:
                        pc = max(pc, 1)
                    dli.setInfo("video", {"playcount": pc})
                    dli.setProperty("WatchedEpisodes", str(wat_num) if wat_num > 0 else "")
                    dli.setProperty("UnWatchedEpisodes", str(max(0, tot_num - wat_num)) if (tot_num > 0 and wat_num > 0) else "")
                    dli.setProperty("is_watched", "true" if pc > 0 else "")
                s_plot = _resolve_spanish_triplet(s_details.get("overview"), (b["s_es"] or {}).get("overview"), (b["s_en"] or {}).get("overview"), "")
                if s_plot and s_plot != NO_TRANSLATION_PLOT:
                    dli.setInfo("video", {"plot": s_plot})
        except Exception:
            pass

        def _enrich_ep(idx, li):
            if idx < len(eps_raw):
                ep = eps_raw[idx]
                eno = ep.get("episode_number")
                ep_es = es_ep_map.get(eno) or {}
                ep_en = en_ep_map.get(eno) or {}
                upd = {}
                ep_plot = _resolve_spanish_triplet(ep.get("overview"), ep_es.get("overview"), ep_en.get("overview"), NO_TRANSLATION_PLOT)
                if ep_plot and ep_plot != NO_TRANSLATION_PLOT:
                    upd["plot"] = ep_plot
                erow = th_ep_map.get(str(eno))
                if erow:
                    epc, _, _ = _extract_tmdbh_watched(erow)
                    upd["playcount"] = epc
                    li.setProperty("is_watched", "true" if epc > 0 else "")
                if upd:
                    li.setInfo("video", upd)

        if not _enrich_rendered_container(self, 10056, _enrich_ep, mon):
            return
        self._bg_complete = True
        self.bundle = None

    def _run_video_progressive(self, mon, b, cfg):
        details = b["details_raw"]
        col_info = details.get("belongs_to_collection")
        ex = None
        try:
            ok = _stream_container_chunks(self, 10052, b["cast_raw"], lambda c: _make_credit_item(c, c.get("character") or "", cfg=cfg), mon)
            if ok:
                ok = _stream_container_chunks(self, 10053, b["sim_raw"], lambda s: b["build_sim_li"](s), mon)
            if ok:
                ok = _stream_container_chunks(self, 10056, b["crew_raw"], lambda pair: _make_credit_item(pair[0], pair[1], cfg=cfg), mon)
            if ok and b["seasons_raw"]:
                ok = _stream_container_chunks(self, 10058, b["seasons_raw"], lambda sn: _make_season_item(sn, details, cfg=cfg, plot_override=_clean_text(sn.get("overview")) or NO_TRANSLATION_PLOT), mon)
            if ok and b["backdrops_raw"]:
                ok = _stream_container_chunks(self, 10055, b["backdrops_raw"], lambda i: _make_image_item(i, kind="fanart", cfg=cfg), mon)
            if ok and b["posters_raw"]:
                ok = _stream_container_chunks(self, 10059, b["posters_raw"], lambda i: _make_image_item(i, kind="poster", cfg=cfg), mon)
            if not ok or mon.abortRequested() or not self._dialog_open:
                return
            if mon.waitForAbort(0.08) or not self._dialog_open:
                return

            ex = ThreadPoolExecutor(max_workers=4)
            f_loc = ex.submit(_get_local_media_cached)
            f_th_det = ex.submit(_tmdbh_directory, "details", self.call_type, self.tmdb_id)
            f_th_sim = ex.submit(_tmdbh_directory, "similar", self.call_type, self.tmdb_id)
            f_th_sn = ex.submit(_tmdbh_directory, "seasons", "tv", self.tmdb_id) if self.call_type == "tv" else None
            f_col = ex.submit(self._fetch_collection_items, col_info, cfg) if (col_info and col_info.get("id")) else None
            if b.get("from_cache"):
                f_es = f_en = f_imgs = None
            else:
                f_es = ex.submit(_tmdb_query, self.call_type, self.tmdb_id, params={"append_to_response": "similar"}, language_override="es-ES")
                f_en = ex.submit(_tmdb_query, self.call_type, self.tmdb_id, params={"append_to_response": "similar"}, language_override="en-US")
                f_imgs = ex.submit(_tmdb_query, self.call_type, self.tmdb_id, get="images", params={"include_image_language": "es,en,null"})

            while not (
                f_loc.done()
                and f_th_det.done()
                and f_th_sim.done()
                and (not f_th_sn or f_th_sn.done())
                and (not f_col or f_col.done())
                and (not f_es or f_es.done())
                and (not f_en or f_en.done())
                and (not f_imgs or f_imgs.done())
            ):
                if mon.abortRequested() or not self._dialog_open or mon.waitForAbort(0.05):
                    return

            if not b.get("from_cache"):
                es_data = (f_es.result() if f_es else None) or {}
                en_data = (f_en.result() if f_en else None) or {}
                imgs = f_imgs.result() if f_imgs else None
                th_det_list = f_th_det.result() or []
                th_det = th_det_list[0] if th_det_list else {}
                th_sim = f_th_sim.result() or []
                b["es_data"] = es_data
                b["en_data"] = en_data
                b["imgs"] = imgs
                b["th_det"] = th_det
                b["th_sim"] = th_sim
                b["es_sim_map"] = {s.get("id"): s for s in ((es_data.get("similar") or {}).get("results") or []) if s.get("id")}
                b["en_sim_map"] = {s.get("id"): s for s in ((en_data.get("similar") or {}).get("results") or []) if s.get("id")}
                b["backdrops_raw"] = list((imgs or {}).get("backdrops") or [])
                b["posters_raw"] = list((imgs or {}).get("posters") or [])
                b["from_cache"] = True
                _cache_set(b["cache_key"], {"details": details, "es_data": es_data, "en_data": en_data, "imgs": imgs, "th_det": th_det, "th_sim": th_sim})
                if b["backdrops_raw"] and not _stream_container_chunks(self, 10055, b["backdrops_raw"], lambda i: _make_image_item(i, kind="fanart", cfg=cfg), mon):
                    return
                if b["posters_raw"] and not _stream_container_chunks(self, 10059, b["posters_raw"], lambda i: _make_image_item(i, kind="poster", cfg=cfg), mon):
                    return
            else:
                th_det_list = f_th_det.result() or []
                th_det = th_det_list[0] if th_det_list else (b.get("th_det") or {})
                th_sim = f_th_sim.result() or b.get("th_sim") or []

            local_media = f_loc.result() or {"movies": {}, "shows": {}}
            th_seasons = (f_th_sn.result() if f_th_sn else []) or []
            col_payload = f_col.result() if f_col else []
        finally:
            if ex is not None:
                try:
                    ex.shutdown(wait=False)
                except Exception:
                    pass

        if mon.abortRequested() or not self._dialog_open:
            return

        loc_items = local_media.get("movies" if self.call_type == "movie" else "shows") or {}
        if col_payload:
            b["collection_raw"] = col_payload
            if not _stream_container_chunks(
                self,
                10057,
                col_payload,
                lambda row: _make_movie_item(row["part"], local_media.get("movies") or {}, cfg=cfg, tmdbh_row=row["th_row"], plot_override=row["plot"], title_override=row["title"])[0],
                mon,
            ):
                return

        try:
            det_ctrl = self.getControl(10051)
            if det_ctrl.size() > 0:
                _apply_video_enrichment_li(det_ctrl.getListItem(0), details, self.call_type == "tv", loc_items, cfg, tmdbh_row=th_det)
        except Exception:
            pass

        if self.call_type == "tv" and th_seasons:
            th_season_map = {str(r.get("season")): r for r in th_seasons if r.get("season") is not None}
            sns_raw = b["seasons_raw"]

            def _enrich_sn(idx, li):
                if idx < len(sns_raw):
                    srow = th_season_map.get(str(sns_raw[idx].get("season_number")))
                    if srow:
                        ep_count = int(li.getProperty("TotalEpisodes") or 0)
                        th_pc, th_wat, th_tot = _extract_tmdbh_watched(srow)
                        wat_num = int(th_wat) if str(th_wat).isdigit() else 0
                        air_ref = int(th_tot) if str(th_tot).isdigit() and int(th_tot) > 0 else ep_count
                        pc = th_pc or (1 if (wat_num > 0 and air_ref > 0 and wat_num >= air_ref) else 0)
                        li.setInfo("video", {"playcount": pc})
                        li.setProperty("WatchedEpisodes", str(wat_num) if wat_num > 0 else "")
                        li.setProperty("UnWatchedEpisodes", str(max(0, ep_count - wat_num)) if (ep_count > 0 and wat_num > 0) else "")
                        li.setProperty("is_watched", "true" if pc > 0 else "")

            if not _enrich_rendered_container(self, 10058, _enrich_sn, mon):
                return

        th_sim_map = _merge_tmdbh_art(th_sim)
        es_sim_map, en_sim_map = b["es_sim_map"], b["en_sim_map"]
        sim_raw = b["sim_raw"]

        def _enrich_sim(idx, li):
            if idx < len(sim_raw):
                s = sim_raw[idx]
                sid = s.get("id")
                _apply_video_enrichment_li(li, s, self.call_type == "tv", loc_items, cfg, tmdbh_row=th_sim_map.get(str(sid)), es_item=es_sim_map.get(sid), en_item=en_sim_map.get(sid))

        if not _enrich_rendered_container(self, 10053, _enrich_sim, mon):
            return
        self._bg_complete = True
        self.bundle = None

    def _fetch_collection_items(self, col_info, cfg):
        sig = cfg["cache_sig"]
        ck = "collection_v2_%s_%s" % (col_info["id"], sig)
        col_cached = _cache_get(ck)
        if col_cached:
            col_data, col_es, col_en = col_cached.get("mx"), col_cached.get("es"), col_cached.get("en")
        else:
            with ThreadPoolExecutor(max_workers=3) as ex:
                fm = ex.submit(_tmdb_query, "collection", col_info["id"], language_override="es-MX")
                fe = ex.submit(_tmdb_query, "collection", col_info["id"], language_override="es-ES")
                fn = ex.submit(_tmdb_query, "collection", col_info["id"], language_override="en-US")
                col_data, col_es, col_en = fm.result(), fe.result() or {}, fn.result() or {}
            if col_data:
                _cache_set(ck, {"mx": col_data, "es": col_es, "en": col_en})
        parts = sorted((col_data or {}).get("parts") or [], key=lambda x: str(x.get("release_date") or ""))
        if len(parts) <= 1:
            return []
        es_col_map = {p.get("id"): p for p in ((col_es or {}).get("parts") or []) if p.get("id")}
        en_col_map = {p.get("id"): p for p in ((col_en or {}).get("parts") or []) if p.get("id")}
        th_col_map = _merge_tmdbh_art(_tmdbh_directory("collection", "collection", col_info["id"]))
        out = []
        for p in parts:
            pid = p.get("id")
            out.append({
                "part": p,
                "th_row": th_col_map.get(str(pid)),
                "plot": _resolve_spanish_triplet(p.get("overview"), (es_col_map.get(pid) or {}).get("overview"), (en_col_map.get(pid) or {}).get("overview"), NO_TRANSLATION_PLOT),
                "title": _clean_text(p.get("title") or (es_col_map.get(pid) or {}).get("title") or p.get("original_title")),
            })
        return out

    def _start_trakt_watch_refresh(self):
        self._refresh_gen += 1
        gen = self._refresh_gen

        def _worker():
            mon = xbmc.Monitor()
            dialog_cond = (
                "Window.IsVisible(selectdialog) | Window.IsVisible(busydialog) | "
                "Window.IsVisible(busydialognocancel) | Window.IsVisible(yesnodialog) | "
                "Window.IsVisible(virtualkeyboard) | Window.IsVisible(numericinput)"
            )
            for _ in range(30):
                if mon.abortRequested() or not self._dialog_open or gen != self._refresh_gen:
                    return
                if xbmc.getCondVisibility(dialog_cond):
                    break
                mon.waitForAbort(0.1)
            for _ in range(600):
                if mon.abortRequested() or not self._dialog_open or gen != self._refresh_gen:
                    return
                if not xbmc.getCondVisibility(dialog_cond):
                    break
                mon.waitForAbort(0.15)
            mon.waitForAbort(0.25)
            if not mon.abortRequested() and self._dialog_open and gen == self._refresh_gen:
                self._refresh_watched_in_place()

        threading.Thread(target=_worker, daemon=True).start()

    def _refresh_watched_in_place(self):
        try:
            det_ctrl = self.getControl(10051)
            det_li = det_ctrl.getListItem(0) if det_ctrl.size() > 0 else None
        except Exception:
            det_li = None

        if self.call_type == "movie":
            rows = _tmdbh_directory("details", "movie", self.tmdb_id)
            row = rows[0] if rows else None
            if row and det_li is not None:
                pc, _, _ = _extract_tmdbh_watched(row)
                old_pc = det_li.getProperty("is_watched")
                det_li.setInfo("video", {"playcount": pc})
                det_li.setProperty("is_watched", "true" if pc > 0 else "")
                if old_pc != ("true" if pc > 0 else ""):
                    self.watched_dirty = True
            return

        if self.call_type == "tv":
            if self.season:
                with ThreadPoolExecutor(max_workers=2) as ex:
                    f_sn = ex.submit(_tmdbh_directory, "seasons", "tv", self.tmdb_id)
                    f_ep = ex.submit(_tmdbh_directory, "episodes", "tv", self.tmdb_id, season=self.season)
                    th_seasons = f_sn.result() or []
                    th_episodes = f_ep.result() or []
                sn_row = next((r for r in th_seasons if str(r.get("season")) == str(self.season)), None)
                if det_li is not None and sn_row:
                    tot_str = det_li.getProperty("TotalEpisodes") or ""
                    tot_num = int(tot_str) if str(tot_str).isdigit() else 0
                    pc, wat_str, tot_row = _extract_tmdbh_watched(sn_row)
                    wat_num = int(wat_str) if str(wat_str).isdigit() else 0
                    air_ref = int(tot_row) if str(tot_row).isdigit() and int(tot_row) > 0 else tot_num
                    if wat_num > 0 and air_ref > 0 and wat_num >= air_ref:
                        pc = max(pc, 1)
                    if det_li.getProperty("WatchedEpisodes") != (str(wat_num) if wat_num > 0 else "") or det_li.getProperty("is_watched") != ("true" if pc > 0 else ""):
                        self.watched_dirty = True
                    det_li.setInfo("video", {"playcount": pc})
                    det_li.setProperty("WatchedEpisodes", str(wat_num) if wat_num > 0 else "")
                    det_li.setProperty("UnWatchedEpisodes", str(max(0, tot_num - wat_num)) if (tot_num > 0 and wat_num > 0) else "")
                    det_li.setProperty("is_watched", "true" if pc > 0 else "")
                ep_map = {str(r.get("episode")): r for r in th_episodes if r.get("episode") is not None}
                try:
                    ep_ctrl = self.getControl(10056)
                    for idx in range(ep_ctrl.size()):
                        eli = ep_ctrl.getListItem(idx)
                        ep_s = eli.getProperty("episode")
                        erow = ep_map.get(str(ep_s))
                        if erow:
                            epc, _, _ = _extract_tmdbh_watched(erow)
                            if eli.getProperty("is_watched") != ("true" if epc > 0 else ""):
                                self.watched_dirty = True
                            eli.setInfo("video", {"playcount": epc})
                            eli.setProperty("is_watched", "true" if epc > 0 else "")
                except Exception:
                    pass
            else:
                with ThreadPoolExecutor(max_workers=2) as ex:
                    f_det = ex.submit(_tmdbh_directory, "details", "tv", self.tmdb_id)
                    f_sn = ex.submit(_tmdbh_directory, "seasons", "tv", self.tmdb_id)
                    det_rows = f_det.result() or []
                    th_seasons = f_sn.result() or []
                drow = det_rows[0] if det_rows else None
                if det_li is not None and drow:
                    tot_str = det_li.getProperty("TotalEpisodes") or ""
                    tot_num = int(tot_str) if str(tot_str).isdigit() else 0
                    pc, wat_str, tot_row = _extract_tmdbh_watched(drow)
                    wat_num = int(wat_str) if str(wat_str).isdigit() else 0
                    air_ref = int(tot_row) if str(tot_row).isdigit() and int(tot_row) > 0 else tot_num
                    if wat_num > 0 and air_ref > 0 and wat_num >= air_ref:
                        pc = max(pc, 1)
                    if det_li.getProperty("WatchedEpisodes") != (str(wat_num) if wat_num > 0 else "") or det_li.getProperty("is_watched") != ("true" if pc > 0 else ""):
                        self.watched_dirty = True
                    det_li.setInfo("video", {"playcount": pc})
                    det_li.setProperty("WatchedEpisodes", str(wat_num) if wat_num > 0 else "")
                    det_li.setProperty("UnWatchedEpisodes", str(max(0, tot_num - wat_num)) if (tot_num > 0 and wat_num > 0) else "")
                    det_li.setProperty("is_watched", "true" if pc > 0 else "")
                sn_map = {str(r.get("season")): r for r in th_seasons if r.get("season") is not None}
                try:
                    sn_ctrl = self.getControl(10058)
                    for idx in range(sn_ctrl.size()):
                        sli = sn_ctrl.getListItem(idx)
                        s_str = sli.getProperty("call_season")
                        srow = sn_map.get(str(s_str))
                        if srow:
                            tot_s = sli.getProperty("TotalEpisodes") or ""
                            tot_sn = int(tot_s) if str(tot_s).isdigit() else 0
                            spc, swat_str, stot_row = _extract_tmdbh_watched(srow)
                            wat_sn = int(swat_str) if str(swat_str).isdigit() else 0
                            air_sn = int(stot_row) if str(stot_row).isdigit() and int(stot_row) > 0 else tot_sn
                            if wat_sn > 0 and air_sn > 0 and wat_sn >= air_sn:
                                spc = max(spc, 1)
                            if sli.getProperty("WatchedEpisodes") != (str(wat_sn) if wat_sn > 0 else "") or sli.getProperty("is_watched") != ("true" if spc > 0 else ""):
                                self.watched_dirty = True
                            sli.setInfo("video", {"playcount": spc})
                            sli.setProperty("WatchedEpisodes", str(wat_sn) if wat_sn > 0 else "")
                            sli.setProperty("UnWatchedEpisodes", str(max(0, tot_sn - wat_sn)) if (tot_sn > 0 and wat_sn > 0) else "")
                            sli.setProperty("is_watched", "true" if spc > 0 else "")
                except Exception:
                    pass

    def onInit(self):
        self._dialog_open = True
        xbmc.executebuiltin("ClearProperty(fentastic.embuary_nextcall,home)")
        if self.first_load:
            self.first_load = False
            if self.season:
                mapping = (
                    (10051, self.bundle["details"]),
                    (10052, self.bundle["cast"]),
                    (10056, self.bundle["episodes"]),
                    (10057, self.bundle["gueststars"]),
                    (10059, self.bundle["posters"]),
                )
            else:
                mapping = (
                    (10051, self.bundle["details"]),
                    (10052, self.bundle["cast"]),
                    (10053, self.bundle["similar"]),
                    (10054, self.bundle["youtube"]),
                    (10055, self.bundle["backdrops"]),
                    (10056, self.bundle["crew"]),
                    (10057, self.bundle["collection"]),
                    (10058, self.bundle["seasons"]),
                    (10059, self.bundle["posters"]),
                )
            for cid, items in mapping:
                try:
                    self.getControl(cid).addItems(items)
                    self._streamed_offsets[cid] = len(items)
                except Exception:
                    pass
        self._start_progressive_loader()

    def onAction(self, action):
        aid = action.getId()
        if aid in (ACTION_PREVIOUS_MENU, ACTION_NAV_BACK, ACTION_PARENT_DIR):
            self.action = {"call": "back" if aid in (ACTION_NAV_BACK, ACTION_PARENT_DIR) else "close"}
            self.close()
        elif aid == ACTION_PLAYER_PLAY:
            fid = self.getFocusId()
            if fid in (10053, 10057):
                c_call = xbmc.getInfoLabel("Container(%s).ListItem.Property(call)" % fid)
                c_id = xbmc.getInfoLabel("Container(%s).ListItem.Property(id)" % fid)
                c_file = xbmc.getInfoLabel("Container(%s).ListItem.Property(file)" % fid)
                if c_call in ("movie", "tv") and c_id:
                    self.action = {
                        "call": "play_direct",
                        "play_type": "movie" if c_call == "movie" else "episode",
                        "id": c_id,
                        "file": c_file,
                    }
                    self.close()
            elif fid == 10056 and self.season:
                ep_num = xbmc.getInfoLabel("Container(10056).ListItem.Property(episode)")
                if ep_num:
                    self.action = {
                        "call": "play_direct",
                        "play_type": "episode",
                        "id": self.tmdb_id,
                        "season": self.season,
                        "episode": ep_num,
                    }
                    self.close()

    def onClick(self, control_id):
        if control_id == 9000:
            if self.call_type == "tv":
                self.action = {
                    "call": "open_tmdbh",
                    "id": self.tmdb_id,
                    "season": self.season,
                }
                self.close()
                return
            local_file = xbmc.getInfoLabel("Container(10051).ListItem.Property(file)")
            self.action = {
                "call": "play_direct",
                "play_type": "movie",
                "id": self.tmdb_id,
                "season": self.season or "1",
                "episode": "1",
                "file": local_file,
            }
            self.close()
            return
        if control_id == 9001:
            title = xbmc.getInfoLabel("Container(10051).ListItem.Title") or xbmc.getInfoLabel("Container(10051).ListItem.Label")
            plot = xbmc.getInfoLabel("Container(10051).ListItem.Plot")
            if plot:
                w = xbmcgui.Window(10000)
                w.setProperty("TextViewer_Header", title)
                w.setProperty("TextViewer_Text", plot)
                xbmc.executebuiltin("ActivateWindow(1102)")
            return
        if control_id == 9002:
            self.action = {"call": "close"}
            self.close()
            return
        if control_id == 9003:
            num = int(xbmc.getInfoLabel("Container(10054).NumItems") or 0)
            if num > 0:
                ytid = xbmc.getInfoLabel("Container(10054).ListItemAbsolute(0).Property(ytid)")
                if ytid:
                    self.action = {"call": "youtube", "ytid": ytid}
                    self.close()
            else:
                xbmcgui.Dialog().notification("FENtastic Plus", "No hay tráiler disponible", xbmcgui.NOTIFICATION_INFO, 2500)
            return
        if control_id == 9005:
            t_type = "movie" if self.call_type == "movie" else "tv"
            _open_trakt_options(t_type, self.tmdb_id, season=self.season)
            self._start_trakt_watch_refresh()
            return

        next_id = xbmc.getInfoLabel("Container(%s).ListItem.Property(id)" % control_id)
        next_call = xbmc.getInfoLabel("Container(%s).ListItem.Property(call)" % control_id)
        next_season = xbmc.getInfoLabel("Container(%s).ListItem.Property(call_season)" % control_id)

        if next_call == "play_episode" and next_id:
            self.action = {
                "call": "play_direct",
                "play_type": "episode",
                "id": next_id,
                "season": xbmc.getInfoLabel("Container(%s).ListItem.Property(season)" % control_id),
                "episode": xbmc.getInfoLabel("Container(%s).ListItem.Property(episode)" % control_id),
            }
            self.close()
        elif next_call in ("person", "movie", "tv") and next_id:
            if str(next_id) != str(self.tmdb_id) or (next_season and str(next_season) != str(self.season)):
                xbmc.executebuiltin("SetProperty(fentastic.embuary_nextcall,true,home)")
                self.action = {"id": next_id, "call": next_call, "season": next_season}
                self.close()
        elif next_call == "image":
            _open_image_gallery(self, control_id)
        elif next_call == "youtube":
            ytid = xbmc.getInfoLabel("Container(%s).ListItem.Property(ytid)" % control_id)
            if ytid:
                self.action = {"call": "youtube", "ytid": ytid}
                self.close()


def _resolve_person_id(query, thumb_hint=""):
    if not query:
        return None
    res = _tmdb_query("search", "person", params={"query": query, "include_adult": "false"}, language_override="es-MX")
    results = (res or {}).get("results") or []
    if not results:
        return None
    if len(results) == 1:
        return results[0]["id"]

    hint_file = os.path.basename((thumb_hint or "").split("?")[0]).lower()
    if hint_file and len(hint_file) > 6:
        for r in results:
            pp = os.path.basename(r.get("profile_path") or "").lower()
            if pp and pp == hint_file:
                return r["id"]

    exact = [r for r in results if (r.get("name") or "").strip().lower() == query.strip().lower()]
    if len(exact) == 1:
        return exact[0]["id"]

    cfg = _get_tmdbh_settings()
    sel_list = []
    for r in results:
        icon = _tmdbh_image_url(r.get("profile_path"), "profile", cfg)
        li = xbmcgui.ListItem(label=r.get("name") or "")
        known = ", ".join((x.get("title") or x.get("name") or "") for x in (r.get("known_for") or [])[:3])
        li.setLabel2(known)
        li.setArt({"icon": "DefaultActor.png", "thumb": icon})
        sel_list.append(li)
    idx = xbmcgui.Dialog().select(query, sel_list, useDetails=True)
    if idx < 0:
        return None
    return results[idx]["id"]


def _release_dialog_obj(d):
    if d is None:
        return
    try:
        d._dialog_open = False
    except Exception:
        pass
    try:
        d.bundle = None
    except Exception:
        pass


def _run_navigator(initial_call, initial_id, initial_season=""):
    monitor = xbmc.Monitor()
    stack = []
    cache_dialogs = OrderedDict()
    cur_call = initial_call
    cur_id = initial_id
    cur_season = initial_season
    skin_path = _get_skin_path()

    def _clear_dialog_cache():
        for old in list(cache_dialogs.values()):
            _release_dialog_obj(old)
        cache_dialogs.clear()

    try:
        while not monitor.abortRequested():
            req_key = "%s:%s:%s" % (cur_call, cur_id, cur_season)
            dlg = cache_dialogs.get(req_key)
            if dlg is not None:
                cache_dialogs.move_to_end(req_key)
            else:
                is_cached = _has_cached_bundle(cur_call, cur_id, cur_season)
                if not is_cached:
                    xbmc.executebuiltin("ActivateWindow(busydialognocancel)")
                try:
                    if cur_call == "person":
                        bundle = _fetch_person_progressive(cur_id)
                        if bundle:
                            dlg = PersonInfoDialog(
                                "script-fentastic-embuary-person.xml",
                                skin_path,
                                "Default",
                                "1080i",
                                tmdb_id=cur_id,
                                bundle=bundle,
                            )
                    elif cur_call == "tv" and cur_season:
                        bundle = _fetch_season_progressive(cur_id, cur_season)
                        if bundle:
                            dlg = VideoInfoDialog(
                                "script-fentastic-embuary-video.xml",
                                skin_path,
                                "Default",
                                "1080i",
                                tmdb_id=cur_id,
                                call_type="tv",
                                season=cur_season,
                                bundle=bundle,
                            )
                    elif cur_call in ("movie", "tv"):
                        bundle = _fetch_video_progressive(cur_call, cur_id)
                        if bundle:
                            dlg = VideoInfoDialog(
                                "script-fentastic-embuary-video.xml",
                                skin_path,
                                "Default",
                                "1080i",
                                tmdb_id=cur_id,
                                call_type=cur_call,
                                season="",
                                bundle=bundle,
                            )
                finally:
                    if not is_cached:
                        xbmc.executebuiltin("Dialog.Close(busydialognocancel)")
                if dlg:
                    cache_dialogs[req_key] = dlg
                    cache_dialogs.move_to_end(req_key)
                    evicted_any = False
                    while len(cache_dialogs) > _MAX_CACHED_DIALOGS:
                        _, old_dlg = cache_dialogs.popitem(last=False)
                        _release_dialog_obj(old_dlg)
                        del old_dlg
                        evicted_any = True
                    if evicted_any:
                        gc.collect()

            if not dlg:
                if stack:
                    cur_call, cur_id, cur_season = stack.pop()
                    continue
                xbmcgui.Dialog().notification("FENtastic Plus", "No se encontró información en TMDb Helper", xbmcgui.NOTIFICATION_INFO, 3000)
                return False

            dlg._dialog_open = True
            dlg.action = {}
            dlg.doModal()
            dlg._dialog_open = False
            act = dlg.action or {}
            next_call = act.get("call")

            if next_call == "refresh":
                dlg = None
                _clear_dialog_cache()
                gc.collect()
                continue
            if next_call == "open_tmdbh":
                _open_tmdbh_series(
                    tmdb_id=act.get("id") or cur_id,
                    season=act.get("season", ""),
                )
                return True
            if next_call == "play_direct":
                _launch_direct_playback(
                    play_type=act.get("play_type", "movie"),
                    tmdb_id=act.get("id") or cur_id,
                    season=act.get("season", ""),
                    episode=act.get("episode", ""),
                    local_file=act.get("file", ""),
                )
                return True
            if next_call == "youtube":
                ytid = act.get("ytid")
                if ytid:
                    xbmc.Player().play("plugin://plugin.video.youtube/play/?video_id=%s" % ytid)
                    while (
                        xbmc.getCondVisibility("Player.HasMedia | Window.IsVisible(busydialog) | Window.IsVisible(busydialognocancel)")
                        and not monitor.abortRequested()
                    ):
                        monitor.waitForAbort(1)
                continue
            if next_call == "back":
                if getattr(dlg, "watched_dirty", False):
                    dlg = None
                    _clear_dialog_cache()
                    gc.collect()
                if stack:
                    cur_call, cur_id, cur_season = stack.pop()
                    continue
                return False
            if next_call in ("person", "movie", "tv") and act.get("id"):
                stack.append((cur_call, cur_id, cur_season))
                cur_call = next_call
                cur_id = act["id"]
                cur_season = act.get("season", "")
                continue
            return False
        return False
    finally:
        try:
            _release_dialog_obj(locals().get("dlg"))
        except Exception:
            pass
        _clear_dialog_cache()
        gc.collect()


def open_person(params):
    tmdb_id = (params.get("tmdb_id") or "").strip()
    query = (params.get("query") or "").strip()
    thumb = (params.get("thumb") or "").strip()
    if not tmdb_id:
        q_low = query.lower()
        if not query or any(tok in q_low for tok in ("página siguiente", "pagina siguiente", "next page", "previous page", "página anterior")):
            return
        xbmc.executebuiltin("ActivateWindow(busydialognocancel)")
        try:
            tmdb_id = _resolve_person_id(query, thumb_hint=thumb)
        finally:
            xbmc.executebuiltin("Dialog.Close(busydialognocancel)")
    if not tmdb_id:
        if query:
            xbmcgui.Dialog().notification("FENtastic Plus", "Actor no encontrado: %s" % query, xbmcgui.NOTIFICATION_INFO, 3000)
        return
    _run_navigator("person", str(tmdb_id))


def open_video(params):
    call_type = (params.get("call") or "movie").strip()
    tmdb_id = (params.get("tmdb_id") or "").strip()
    season = (params.get("season") or "").strip()
    if not tmdb_id:
        return
    _run_navigator(call_type, str(tmdb_id), str(season))


def _get_player_media_info():
    item = {}
    try:
        ap = xbmc.executeJSONRPC(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "Player.GetActivePlayers"}))
        players = (json.loads(ap or "{}").get("result") or [])
        video_players = [p for p in players if p.get("type") == "video"]
        if video_players:
            pid = video_players[0].get("playerid", 1)
            res = xbmc.executeJSONRPC(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "Player.GetItem",
                        "params": {
                            "playerid": pid,
                            "properties": [
                                "title",
                                "originaltitle",
                                "showtitle",
                                "year",
                                "uniqueid",
                                "imdbnumber",
                                "cast",
                                "season",
                                "episode",
                            ],
                        },
                    }
                )
            )
            item = (json.loads(res or "{}").get("result") or {}).get("item") or {}
    except Exception:
        item = {}

    uid = item.get("uniqueid") or {}
    showtitle = (item.get("showtitle") or xbmc.getInfoLabel("VideoPlayer.TVShowTitle") or "").strip()
    title = (item.get("title") or xbmc.getInfoLabel("VideoPlayer.Title") or "").strip()
    originaltitle = (item.get("originaltitle") or "").strip()
    year_raw = item.get("year") or xbmc.getInfoLabel("VideoPlayer.Year") or ""
    year = str(year_raw).strip() if str(year_raw).strip().isdigit() else ""
    season_raw = item.get("season") if item.get("season") not in (None, -1) else xbmc.getInfoLabel("VideoPlayer.Season")
    episode_raw = item.get("episode") if item.get("episode") not in (None, -1) else xbmc.getInfoLabel("VideoPlayer.Episode")
    season = str(season_raw).strip() if str(season_raw).strip().isdigit() and int(season_raw) >= 0 else ""
    episode = str(episode_raw).strip() if str(episode_raw).strip().isdigit() and int(episode_raw) > 0 else ""

    tmdb_id = str(uid.get("tmdb") or xbmc.getInfoLabel("VideoPlayer.UniqueID(tmdb)") or "").strip()
    imdb_id = str(uid.get("imdb") or item.get("imdbnumber") or "").strip()
    if not imdb_id.startswith("tt"):
        imdb_id = ""

    media_type = "tv" if (showtitle or item.get("type") == "episode" or (season and episode)) else "movie"
    display_title = showtitle or title or originaltitle
    return {
        "call_type": media_type,
        "tmdb_id": tmdb_id,
        "imdb_id": imdb_id,
        "title": title,
        "showtitle": showtitle,
        "originaltitle": originaltitle,
        "display_title": display_title,
        "year": year,
        "season": season,
        "episode": episode,
        "kodi_cast": item.get("cast") or [],
    }


def _resolve_tmdb_id_for_player(info):
    call_type = info.get("call_type") or "movie"
    if info.get("tmdb_id"):
        return call_type, str(info["tmdb_id"])

    imdb_id = info.get("imdb_id") or ""
    if imdb_id:
        fk = "find_imdb_%s" % imdb_id
        f_data = _cache_get(fk)
        if not f_data:
            f_data = _tmdb_query("find", imdb_id, params={"external_source": "imdb_id"}, language_override="es-MX")
            _cache_set(fk, f_data)
        if f_data:
            if call_type == "tv" and f_data.get("tv_results"):
                return "tv", str(f_data["tv_results"][0]["id"])
            if f_data.get("movie_results"):
                return "movie", str(f_data["movie_results"][0]["id"])
            if f_data.get("tv_results"):
                return "tv", str(f_data["tv_results"][0]["id"])

    query = info.get("showtitle") or info.get("title") or info.get("originaltitle") or ""
    if not query:
        return call_type, ""
    sk = "search_osd_%s_%s_%s" % (call_type, query.lower(), info.get("year") or "")
    s_data = _cache_get(sk)
    if not s_data:
        params = {"query": query, "include_adult": "false"}
        if call_type == "movie" and info.get("year"):
            params["year"] = info["year"]
        s_data = _tmdb_query("search", call_type, params=params, language_override="es-MX")
        _cache_set(sk, s_data)
    results = (s_data or {}).get("results") or []
    if not results and call_type == "movie" and info.get("year"):
        s_data = _tmdb_query("search", call_type, params={"query": query, "include_adult": "false"}, language_override="es-MX")
        results = (s_data or {}).get("results") or []
    if results and results[0].get("id"):
        return call_type, str(results[0]["id"])
    return call_type, ""


def _build_osd_cast_plugin_url(call_type, tmdb_id, season="", episode=""):
    if not tmdb_id:
        return "plugin://plugin.video.themoviedb.helper/?info=empty"
    if call_type == "tv":
        if season and episode:
            dbtype = "episode"
        elif season:
            dbtype = "season"
        else:
            dbtype = "tvshow"
    else:
        dbtype = "movie"
    q = {
        "info": "cast",
        "tmdb_type": call_type,
        "tmdb_id": str(tmdb_id),
        "dbtype": dbtype,
        "reload": str(int(datetime.datetime.now().timestamp())),
    }
    if call_type == "tv" and season:
        q["season"] = str(season)
        if episode:
            q["episode"] = str(episode)
    return "plugin://plugin.video.themoviedb.helper/?" + urlencode(q)


def _build_osd_collection_plugin_url(collection_id):
    if not collection_id:
        return ""
    q = {
        "info": "collection",
        "tmdb_type": "collection",
        "tmdb_id": str(collection_id),
        "reload": str(int(datetime.datetime.now().timestamp())),
    }
    return "plugin://plugin.video.themoviedb.helper/?" + urlencode(q)


def _resolve_osd_collection(tmdb_id, details=None):
    # Devuelve dict {id, name, parts} solo si la película pertenece a una colección con más de una parte.
    if not tmdb_id:
        return None
    cache_key = "osd_collection_v2_%s" % tmdb_id
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached
    res = {"id": None, "name": "", "parts": []}
    try:
        det = details if isinstance(details, dict) else (_tmdb_query("movie", tmdb_id, language_override="es-MX") or {})
        col = det.get("belongs_to_collection") or {}
        if col.get("id"):
            col_data = _tmdb_query("collection", col["id"], language_override="es-MX") or {}
            raw_parts = [p for p in (col_data.get("parts") or []) if p and p.get("id")]
            if len(raw_parts) > 1:
                raw_parts.sort(key=lambda p: (str(p.get("release_date") or "9999-99-99"), str(p.get("title") or p.get("original_title") or "")))
                compact_parts = []
                for p in raw_parts:
                    compact_parts.append(
                        {
                            "id": p.get("id"),
                            "title": p.get("title") or p.get("original_title") or "",
                            "original_title": p.get("original_title") or "",
                            "poster_path": p.get("poster_path") or "",
                            "release_date": p.get("release_date") or "",
                        }
                    )
                res = {
                    "id": col["id"],
                    "name": col_data.get("name") or col.get("name") or "",
                    "parts": compact_parts,
                }
    except Exception:
        pass
    try:
        _cache_set(cache_key, res)
    except Exception:
        pass
    return res


def _osd_mem_get(cast_key):
    with _OSD_LOCK:
        entry = _OSD_CACHE.get(cast_key)
        if entry is not None:
            _OSD_CACHE.move_to_end(cast_key)
        return entry


def _osd_mem_set(cast_key, entry):
    with _OSD_LOCK:
        _OSD_CACHE[cast_key] = entry
        _OSD_CACHE.move_to_end(cast_key)
        while len(_OSD_CACHE) > _OSD_CACHE_MAX:
            _OSD_CACHE.popitem(last=False)


def _compact_cast_rows(raw_cast, max_items=160):
    rows = []
    seen = set()
    for p in (raw_cast or []):
        if not isinstance(p, dict):
            continue
        pid = p.get("id") or ""
        name = (p.get("name") or "").strip()
        if not name:
            continue
        dedupe_key = str(pid) if pid else name.lower()
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        role = (p.get("character") or p.get("role") or "").strip()
        if not role:
            roles_list = p.get("roles") or []
            if roles_list and isinstance(roles_list[0], dict):
                role = (roles_list[0].get("character") or "").strip()
        rows.append(
            {
                "id": pid,
                "name": name,
                "character": role,
                "profile_path": p.get("profile_path") or "",
                "thumb": p.get("thumb") or "",
            }
        )
        if len(rows) >= max_items:
            break
    return rows


def _make_osd_cast_listitem(row, cfg=None):
    cfg = cfg or _get_tmdbh_settings()
    thumb = row.get("thumb") or _tmdbh_image_url(row.get("profile_path"), "profile", cfg)
    li = xbmcgui.ListItem(label=row.get("name") or "")
    role = row.get("character") or ""
    li.setLabel2(role)
    li.setProperty("role", role)
    pid = str(row.get("id") or "")
    li.setProperty("id", pid)
    li.setProperty("tmdb_id", pid)
    li.setProperty("call", "person")
    li.setArt({"icon": "DefaultActor.png", "thumb": thumb, "poster": thumb})
    return li


def _make_osd_collection_listitem(part, cfg=None):
    cfg = cfg or _get_tmdbh_settings()
    poster = _tmdbh_image_url(part.get("poster_path"), "poster", cfg)
    title = part.get("title") or part.get("original_title") or ""
    year = _date_year(part.get("release_date"))
    li = xbmcgui.ListItem(label=title)
    li.setLabel2(year)
    pid = str(part.get("id") or "")
    li.setProperty("id", pid)
    li.setProperty("tmdb_id", pid)
    li.setProperty("call", "movie")
    li.setArt({"icon": "DefaultMovies.png", "poster": poster, "thumb": poster})
    return li


def _fetch_osd_cast_and_details(call_type, tmdb_id, season="", episode="", info=None):
    cast_key = "%s|%s|%s|%s" % (call_type, tmdb_id or "", season or "", episode or "")
    disk_key = "osd_cast_v2_%s" % cast_key
    cached_cast = _cache_get(disk_key) if tmdb_id else None
    movie_details = None

    if cached_cast is not None:
        return cached_cast, None

    raw_cast = []
    try:
        if tmdb_id:
            if call_type == "movie":
                det = _tmdb_query("movie", tmdb_id, params={"append_to_response": "credits"}, language_override="es-MX") or {}
                movie_details = det
                raw_cast = ((det.get("credits") or {}).get("cast") or [])
                if not raw_cast:
                    cr = _tmdb_query("movie", tmdb_id, "credits", language_override="es-MX") or {}
                    raw_cast = cr.get("cast") or []
            else:
                if season and episode:
                    ep_cr = _tmdb_query(
                        "tv",
                        tmdb_id,
                        "season",
                        season,
                        get3="episode",
                        get4=episode,
                        get5="credits",
                        language_override="es-MX",
                    ) or {}
                    raw_cast.extend(ep_cr.get("cast") or [])
                    raw_cast.extend(ep_cr.get("guest_stars") or [])
                tv_cr = _tmdb_query("tv", tmdb_id, "credits", language_override="es-MX") or {}
                raw_cast.extend(tv_cr.get("cast") or [])
    except Exception:
        pass

    if not raw_cast and info and info.get("kodi_cast"):
        for kc in info["kodi_cast"]:
            if not isinstance(kc, dict) or not kc.get("name"):
                continue
            raw_cast.append(
                {
                    "id": "",
                    "name": kc.get("name") or "",
                    "character": kc.get("role") or "",
                    "thumb": kc.get("thumbnail") or "",
                }
            )

    rows = _compact_cast_rows(raw_cast)
    if tmdb_id and rows:
        try:
            _cache_set(disk_key, rows)
        except Exception:
            pass
    return rows, movie_details


def _build_osd_cast_key(info, call_type, tmdb_id):
    ident = str(tmdb_id or info.get("imdb_id") or info.get("display_title") or "").strip().lower()
    return "%s|%s|%s|%s" % (call_type, ident, info.get("season") or "", info.get("episode") or "")


def clear_osd_state():
    home = xbmcgui.Window(10000)
    for prop in (
        "fentastic.osd_cast_key",
        "fentastic.osd_cast_title",
        "fentastic.osd_cast_status",
        "fentastic.osd_cast_scrolled",
        "fentastic.osd_cast_has_prev",
        "fentastic.osd_cast_url",
        "fentastic.osd_cast_json",
        "fentastic.osd_collection_key",
        "fentastic.osd_collection_title",
        "fentastic.osd_collection_status",
        "fentastic.osd_collection_available",
        "fentastic.osd_collection_page",
        "fentastic.osd_collection_url",
        "fentastic.osd_collection_json",
    ):
        home.clearProperty(prop)


def _serialize_osd_cast_rows(rows, cfg=None):
    cfg = cfg or _get_tmdbh_settings()
    out = []
    for row in (rows or []):
        if not isinstance(row, dict):
            continue
        thumb = row.get("thumb") or _tmdbh_image_url(row.get("profile_path"), "profile", cfg)
        out.append(
            {
                "id": row.get("id") or "",
                "name": row.get("name") or "",
                "character": row.get("character") or "",
                "thumb": thumb,
            }
        )
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


def _serialize_osd_collection_parts(parts, cfg=None):
    cfg = cfg or _get_tmdbh_settings()
    out = []
    for part in (parts or []):
        if not isinstance(part, dict):
            continue
        poster = _tmdbh_image_url(part.get("poster_path"), "poster", cfg)
        out.append(
            {
                "id": part.get("id") or "",
                "title": part.get("title") or part.get("original_title") or "",
                "year": _date_year(part.get("release_date")),
                "poster": poster,
            }
        )
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


def _build_local_osd_url(mode, cast_key):
    return "plugin://script.fentastic.helper/?" + urlencode({"mode": mode, "key": str(cast_key or "")})


def _publish_osd_cast(entry_cast_rows, cast_key, cfg=None):
    home = xbmcgui.Window(10000)
    if entry_cast_rows:
        cast_json = _serialize_osd_cast_rows(entry_cast_rows, cfg)
        home.setProperty("fentastic.osd_cast_json", cast_json)
        home.setProperty("fentastic.osd_cast_status", "ready")
        url = _build_local_osd_url("osd_cast", cast_key)
        if home.getProperty("fentastic.osd_cast_url") != url:
            home.setProperty("fentastic.osd_cast_url", url)
    else:
        home.clearProperty("fentastic.osd_cast_json")
        home.setProperty("fentastic.osd_cast_status", "empty")
        empty_url = _build_local_osd_url("osd_empty", cast_key)
        if home.getProperty("fentastic.osd_cast_url") != empty_url:
            home.setProperty("fentastic.osd_cast_url", empty_url)


def _publish_osd_collection(col_data, cast_key, cfg=None):
    home = xbmcgui.Window(10000)
    if col_data and col_data.get("id") and col_data.get("parts"):
        home.setProperty("fentastic.osd_collection_title", col_data.get("name") or "")
        home.setProperty("fentastic.osd_collection_key", str(col_data["id"]))
        home.setProperty("fentastic.osd_collection_available", "true")
        col_json = _serialize_osd_collection_parts(col_data["parts"], cfg)
        home.setProperty("fentastic.osd_collection_json", col_json)
        home.setProperty("fentastic.osd_collection_status", "ready")
        url = _build_local_osd_url("osd_collection", cast_key)
        if home.getProperty("fentastic.osd_collection_url") != url:
            home.setProperty("fentastic.osd_collection_url", url)
    else:
        home.clearProperty("fentastic.osd_collection_title")
        home.clearProperty("fentastic.osd_collection_key")
        home.clearProperty("fentastic.osd_collection_available")
        home.clearProperty("fentastic.osd_collection_json")
        home.clearProperty("fentastic.osd_collection_url")
        home.setProperty("fentastic.osd_collection_status", "none")
        if home.getProperty("fentastic.osd_collection_page"):
            home.clearProperty("fentastic.osd_collection_page")
            if xbmc.getCondVisibility("Window.IsActive(videoosd)"):
                xbmc.executebuiltin("SetFocus(9050)")


def _sync_osd_focus_when_open():
    if not xbmc.getCondVisibility("Window.IsActive(videoosd)"):
        return
    if xbmc.getCondVisibility("Control.HasFocus(9051)"):
        try:
            if int(xbmc.getInfoLabel("Container(9050).NumItems") or 0) > 0:
                xbmc.executebuiltin("SetFocus(9050,0)")
        except Exception:
            pass
    if xbmc.getCondVisibility("Control.HasFocus(9053)"):
        try:
            if int(xbmc.getInfoLabel("Container(9052).NumItems") or 0) > 0:
                xbmc.executebuiltin("SetFocus(9052,0)")
        except Exception:
            pass


def _ensure_osd_entry(info, call_type, tmdb_id, mon=None, stream_if_open=False):
    cast_key = _build_osd_cast_key(info, call_type, tmdb_id)
    home = xbmcgui.Window(10000)

    cached_entry = _osd_mem_get(cast_key)
    if cached_entry is not None:
        return cast_key, cached_entry

    title = info.get("display_title") or ""
    if call_type == "tv" and info.get("season") and info.get("episode"):
        try:
            title = "%s · %sx%02d" % (title, int(info["season"]), int(info["episode"]))
        except Exception:
            pass
    if title:
        home.setProperty("fentastic.osd_cast_title", title)

    if home.getProperty("fentastic.osd_cast_key") != cast_key:
        home.setProperty("fentastic.osd_cast_key", cast_key)
        home.setProperty("fentastic.osd_cast_status", "loading")
        home.clearProperty("fentastic.osd_cast_json")
        home.clearProperty("fentastic.osd_cast_url")
        home.clearProperty("fentastic.osd_collection_available")
        home.clearProperty("fentastic.osd_collection_title")
        home.clearProperty("fentastic.osd_collection_key")
        home.clearProperty("fentastic.osd_collection_json")
        home.clearProperty("fentastic.osd_collection_url")
        home.setProperty("fentastic.osd_collection_status", "loading" if call_type == "movie" else "none")
    elif not home.getProperty("fentastic.osd_cast_status"):
        home.setProperty("fentastic.osd_cast_status", "loading")

    cfg = _get_tmdbh_settings()
    cast_rows, movie_details = _fetch_osd_cast_and_details(
        call_type,
        tmdb_id,
        info.get("season") or "",
        info.get("episode") or "",
        info=info,
    )
    # Publicar reparto al instante sin esperar la descarga de colección
    _publish_osd_cast(cast_rows, cast_key, cfg)

    if call_type == "movie" and isinstance(movie_details, dict):
        bcol = movie_details.get("belongs_to_collection") or {}
        if bcol.get("id"):
            home.setProperty("fentastic.osd_collection_available", "true")
            if bcol.get("name"):
                home.setProperty("fentastic.osd_collection_title", bcol["name"])

    col_data = None
    if call_type == "movie" and tmdb_id:
        col_data = _resolve_osd_collection(tmdb_id, details=movie_details)
    _publish_osd_collection(col_data, cast_key, cfg)

    entry = {
        "cast_key": cast_key,
        "title": title,
        "cast": cast_rows or [],
        "col_id": (col_data or {}).get("id"),
        "col_name": (col_data or {}).get("name") or "",
        "col_parts": (col_data or {}).get("parts") or [],
        "cast_json": home.getProperty("fentastic.osd_cast_json") or "",
        "col_json": home.getProperty("fentastic.osd_collection_json") or "",
    }
    _osd_mem_set(cast_key, entry)
    _sync_osd_focus_when_open()
    return cast_key, entry


def _sync_home_props_from_entry(entry):
    home = xbmcgui.Window(10000)
    cast_key = entry["cast_key"]
    if entry.get("title") and home.getProperty("fentastic.osd_cast_title") != entry["title"]:
        home.setProperty("fentastic.osd_cast_title", entry["title"])
    if home.getProperty("fentastic.osd_cast_key") != cast_key:
        home.setProperty("fentastic.osd_cast_key", cast_key)

    if entry.get("cast"):
        if home.getProperty("fentastic.osd_cast_status") != "ready":
            home.setProperty("fentastic.osd_cast_status", "ready")
        cast_json = entry.get("cast_json") or _serialize_osd_cast_rows(entry["cast"])
        entry["cast_json"] = cast_json
        if home.getProperty("fentastic.osd_cast_json") != cast_json:
            home.setProperty("fentastic.osd_cast_json", cast_json)
        url = _build_local_osd_url("osd_cast", cast_key)
        if home.getProperty("fentastic.osd_cast_url") != url:
            home.setProperty("fentastic.osd_cast_url", url)
    else:
        if home.getProperty("fentastic.osd_cast_status") != "empty":
            home.setProperty("fentastic.osd_cast_status", "empty")
        empty_url = _build_local_osd_url("osd_empty", cast_key)
        if home.getProperty("fentastic.osd_cast_url") != empty_url:
            home.setProperty("fentastic.osd_cast_url", empty_url)

    if entry.get("col_id") and entry.get("col_parts"):
        if home.getProperty("fentastic.osd_collection_title") != (entry.get("col_name") or ""):
            home.setProperty("fentastic.osd_collection_title", entry.get("col_name") or "")
        if home.getProperty("fentastic.osd_collection_key") != str(entry["col_id"]):
            home.setProperty("fentastic.osd_collection_key", str(entry["col_id"]))
        if home.getProperty("fentastic.osd_collection_available") != "true":
            home.setProperty("fentastic.osd_collection_available", "true")
        if home.getProperty("fentastic.osd_collection_status") != "ready":
            home.setProperty("fentastic.osd_collection_status", "ready")
        col_json = entry.get("col_json") or _serialize_osd_collection_parts(entry["col_parts"])
        entry["col_json"] = col_json
        if home.getProperty("fentastic.osd_collection_json") != col_json:
            home.setProperty("fentastic.osd_collection_json", col_json)
        col_url = _build_local_osd_url("osd_collection", cast_key)
        if home.getProperty("fentastic.osd_collection_url") != col_url:
            home.setProperty("fentastic.osd_collection_url", col_url)
    else:
        home.clearProperty("fentastic.osd_collection_title")
        home.clearProperty("fentastic.osd_collection_key")
        home.clearProperty("fentastic.osd_collection_available")
        home.clearProperty("fentastic.osd_collection_json")
        home.clearProperty("fentastic.osd_collection_url")
        if home.getProperty("fentastic.osd_collection_status") != "none":
            home.setProperty("fentastic.osd_collection_status", "none")


def osd_service_tick(mon):
    if xbmc.getCondVisibility("VideoPlayer.Content(LiveTV)"):
        return
    info = _get_player_media_info()
    if not (info.get("tmdb_id") or info.get("imdb_id") or info.get("display_title")):
        return
    quick_key = _build_osd_cast_key(info, info.get("call_type") or "movie", info.get("tmdb_id") or "")
    entry = _osd_mem_get(quick_key)
    if entry is None:
        home = xbmcgui.Window(10000)
        call_type = info.get("call_type") or "movie"
        if home.getProperty("fentastic.osd_cast_key") != quick_key:
            home.setProperty("fentastic.osd_cast_key", quick_key)
            home.setProperty("fentastic.osd_cast_status", "loading")
            home.clearProperty("fentastic.osd_cast_json")
            home.clearProperty("fentastic.osd_cast_url")
            home.clearProperty("fentastic.osd_collection_available")
            home.clearProperty("fentastic.osd_collection_title")
            home.clearProperty("fentastic.osd_collection_key")
            home.clearProperty("fentastic.osd_collection_json")
            home.clearProperty("fentastic.osd_collection_url")
            home.setProperty("fentastic.osd_collection_status", "loading" if call_type == "movie" else "none")

        with _OSD_LOCK:
            if quick_key in _OSD_INFLIGHT:
                return
            _OSD_INFLIGHT.add(quick_key)

        def _bg_prepare():
            try:
                ct, tid = _resolve_tmdb_id_for_player(info)
                resolved_key, res_entry = _ensure_osd_entry(info, ct, tid, mon=mon)
                if resolved_key != quick_key:
                    _osd_mem_set(quick_key, res_entry)
                _sync_home_props_from_entry(res_entry)
                _sync_osd_focus_when_open()
            finally:
                with _OSD_LOCK:
                    _OSD_INFLIGHT.discard(quick_key)

        threading.Thread(target=_bg_prepare, daemon=True).start()
        return

    _sync_home_props_from_entry(entry)
    _sync_osd_focus_when_open()


def prepare_osd_cast(params=None):
    if xbmc.getCondVisibility("VideoPlayer.Content(LiveTV)"):
        return
    home = xbmcgui.Window(10000)
    if home.getProperty("fentastic.osd_service_alive") == "true":
        entry = _osd_mem_get(home.getProperty("fentastic.osd_cast_key") or "")
        if entry:
            _sync_home_props_from_entry(entry)
            _sync_osd_focus_when_open()
            return

    info = _get_player_media_info()
    if not (info.get("tmdb_id") or info.get("imdb_id") or info.get("display_title")):
        return
    call_type, tmdb_id = _resolve_tmdb_id_for_player(info)
    _cast_key, entry = _ensure_osd_entry(info, call_type, tmdb_id)
    _sync_home_props_from_entry(entry)
    _sync_osd_focus_when_open()


def open_osd_cast(params=None):
    home = xbmcgui.Window(10000)
    if not home.getProperty("fentastic.osd_cast_scrolled"):
        return
    try:
        cur_num = int(xbmc.getInfoLabel("Container(9050).NumItems") or 0)
    except Exception:
        cur_num = 0
    if cur_num > 0:
        if not xbmc.getCondVisibility("Control.HasFocus(9050) | Control.HasFocus(9052)"):
            xbmc.executebuiltin("SetFocus(9050,0)")
        return

    if not xbmc.getCondVisibility("Control.HasFocus(9050) | Control.HasFocus(9051) | Control.HasFocus(9052) | Control.HasFocus(9053)"):
        xbmc.executebuiltin("SetFocus(9051)")

    if home.getProperty("fentastic.osd_service_alive") != "true":
        prepare_osd_cast(params)
    else:
        mon = xbmc.Monitor()
        for _ in range(120):
            if mon.abortRequested() or not xbmc.getCondVisibility("Window.IsActive(videoosd)") or not home.getProperty("fentastic.osd_cast_scrolled"):
                return
            try:
                num = int(xbmc.getInfoLabel("Container(9050).NumItems") or 0)
            except Exception:
                num = 0
            if num > 0:
                if xbmc.getCondVisibility("Control.HasFocus(9051)"):
                    xbmc.executebuiltin("SetFocus(9050,0)")
                break
            if home.getProperty("fentastic.osd_cast_status") in ("empty", "none"):
                break
            mon.waitForAbort(0.05)


def close_osd_cast(params=None):
    home = xbmcgui.Window(10000)
    home.clearProperty("fentastic.osd_collection_page")
    home.clearProperty("fentastic.osd_cast_scrolled")
    xbmc.Monitor().waitForAbort(0.08)
    xbmc.executebuiltin("SetFocus(602)")


def goto_osd_collection_page(params=None):
    home = xbmcgui.Window(10000)
    if not home.getProperty("fentastic.osd_collection_page"):
        return
    try:
        cur_num = int(xbmc.getInfoLabel("Container(9052).NumItems") or 0)
    except Exception:
        cur_num = 0
    if cur_num > 0:
        xbmc.executebuiltin("SetFocus(9052)")
        return
    if not xbmc.getCondVisibility("Control.HasFocus(9052) | Control.HasFocus(9053)"):
        xbmc.executebuiltin("SetFocus(9053)")
    mon = xbmc.Monitor()
    for _ in range(160):
        if mon.abortRequested() or not xbmc.getCondVisibility("Window.IsActive(videoosd)"):
            break
        if not home.getProperty("fentastic.osd_collection_page") or not home.getProperty("fentastic.osd_cast_scrolled"):
            return
        if home.getProperty("fentastic.osd_collection_status") == "none":
            home.clearProperty("fentastic.osd_collection_page")
            xbmc.executebuiltin("SetFocus(9050)")
            return
        try:
            num = int(xbmc.getInfoLabel("Container(9052).NumItems") or 0)
        except Exception:
            num = 0
        if num > 0:
            xbmc.executebuiltin("SetFocus(9052)")
            return
        if home.getProperty("fentastic.osd_collection_status") == "empty":
            return
        mon.waitForAbort(0.05)


def goto_osd_cast_page(params=None):
    home = xbmcgui.Window(10000)
    if not home.getProperty("fentastic.osd_cast_scrolled"):
        return
    xbmc.Monitor().waitForAbort(0.08)
    if not home.getProperty("fentastic.osd_cast_scrolled") or home.getProperty("fentastic.osd_collection_page"):
        return
    xbmc.executebuiltin("SetFocus(9050)")


def prev_osd_cast_page(params=None):
    home = xbmcgui.Window(10000)
    home.clearProperty("fentastic.osd_cast_has_prev")
    xbmc.executebuiltin("SetFocus(9050,0)")
