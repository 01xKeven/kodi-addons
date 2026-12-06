import json
import os
import threading
import time
from datetime import datetime, timezone
import xbmcvfs
from jurialmunkey.parser import try_int
from jurialmunkey.window import get_property
from tmdbhelper.lib.addon.plugin import ADDONDATA, get_setting
from tmdbhelper.lib.addon.logger import kodi_log

_OUTBOX_LOCK = threading.Lock()
_MAX_AGE_SECS = 14 * 86400
_MAX_ATTEMPTS = 200


def _get_outbox_path():
    base = xbmcvfs.translatePath(ADDONDATA)
    return os.path.join(base, 'trakt_outbox.json')


def _read_queue_unlocked(path):
    if not path or not os.path.exists(path):
        return []
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _write_queue_unlocked(path, items):
    parent = os.path.dirname(path)
    if parent and not os.path.exists(parent):
        os.makedirs(parent, exist_ok=True)
    if not items:
        if os.path.exists(path):
            try:
                os.remove(path)
            except Exception:
                pass
        return
    tmp = f'{path}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(items, f, ensure_ascii=False)
    os.replace(tmp, path)


def has_pending():
    path = _get_outbox_path()
    if not os.path.exists(path):
        return False
    with _OUTBOX_LOCK:
        return bool(_read_queue_unlocked(path))


def _enqueue(entry):
    path = _get_outbox_path()
    with _OUTBOX_LOCK:
        items = _read_queue_unlocked(path)
        dedupe_key = (entry.get('kind'), entry.get('content_id'))
        items = [x for x in items if (x.get('kind'), x.get('content_id')) != dedupe_key]
        items.append(entry)
        _write_queue_unlocked(path, items)


def build_rating_postdata(tmdb_type, tmdb_id, rating, season=None, episode=None):
    tid = try_int(tmdb_id)
    if tmdb_type == 'movie':
        return {'movies': [{'ids': {'tmdb': tid}, 'rating': rating}]}
    return {
        'shows': [{
            'ids': {'tmdb': tid},
            'seasons': [{'number': try_int(season), 'episodes': [{'number': try_int(episode), 'rating': rating}]}],
        }]
    }


def enqueue_stop(tmdb_type, tmdb_id, progress, season=0, episode=0, scrobble_item=None, content_id=''):
    if not tmdb_type or not tmdb_id:
        return False
    prog = float(progress or 0.0)
    if prog <= 0:
        return False
    now_iso = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z')
    tid = try_int(tmdb_id)
    cid = content_id or f'{tmdb_type}.{tmdb_id}.{season or 0}.{episode or 0}'
    if prog >= 80.0:
        if tmdb_type == 'movie':
            postdata = {'movies': [{'ids': {'tmdb': tid}, 'watched_at': now_iso}]}
        else:
            if not season or not episode:
                return False
            postdata = {
                'shows': [{
                    'ids': {'tmdb': tid},
                    'seasons': [{'number': try_int(season), 'episodes': [{'number': try_int(episode), 'watched_at': now_iso}]}],
                }]
            }
        _enqueue({
            'kind': 'history',
            'content_id': cid,
            'postdata': postdata,
            'created_at': time.time(),
            'attempts': 0,
        })
        kodi_log(f'TRAKT OUTBOX: queued history (offline stop >=80%) for {cid}', 2)
        return True

    if not scrobble_item:
        return False
    item_copy = dict(scrobble_item)
    item_copy['progress'] = prog
    _enqueue({
        'kind': 'scrobble_stop',
        'content_id': cid,
        'postdata': item_copy,
        'created_at': time.time(),
        'attempts': 0,
    })
    kodi_log(f'TRAKT OUTBOX: queued scrobble/stop ({prog:.1f}%) for {cid}', 2)
    return True


def enqueue_rating(tmdb_type, tmdb_id, rating, season=None, episode=None, label=''):
    if not tmdb_type or not tmdb_id or not rating:
        return False
    cid = f'{tmdb_type}.{tmdb_id}.{season or 0}.{episode or 0}'
    postdata = build_rating_postdata(tmdb_type, tmdb_id, rating, season=season, episode=episode)
    _enqueue({
        'kind': 'rating',
        'content_id': cid,
        'label': label or cid,
        'postdata': postdata,
        'created_at': time.time(),
        'attempts': 0,
    })
    kodi_log(f'TRAKT OUTBOX: queued rating ({rating}/10) for {cid}', 2)
    return True


def flush_outbox(trakt_api=None):
    if not has_pending():
        return 0
    if not get_property('TraktIsAuth', is_type=float) or not get_setting('trakt_token', 'str'):
        return 0
    if trakt_api is None:
        from tmdbhelper.lib.api.trakt.api import TraktAPI
        trakt_api = TraktAPI()
    if not getattr(trakt_api, 'is_authorized', False):
        return 0

    path = _get_outbox_path()
    with _OUTBOX_LOCK:
        items = _read_queue_unlocked(path)
    if not items:
        return 0

    now_ts = time.time()
    remaining = []
    synced_count = 0
    synced_history = False
    network_failed = False

    for idx, entry in enumerate(items):
        if network_failed:
            remaining.extend(items[idx:])
            break
        created = float(entry.get('created_at') or now_ts)
        attempts = int(entry.get('attempts') or 0)
        if (now_ts - created) > _MAX_AGE_SECS or attempts >= _MAX_ATTEMPTS:
            continue

        kind = entry.get('kind')
        postdata = entry.get('postdata')
        if not kind or not postdata:
            continue

        if kind == 'history':
            endpoint = ('sync', 'history')
        elif kind == 'scrobble_stop':
            endpoint = ('scrobble', 'stop')
        elif kind == 'rating':
            endpoint = ('sync', 'ratings')
        else:
            continue

        resp = None
        try:
            resp = trakt_api.post_response(*endpoint, postdata=postdata)
        except Exception:
            resp = None

        status = getattr(resp, 'status_code', None) if resp is not None else None
        if status in (200, 201, 204):
            synced_count += 1
            if kind == 'history':
                synced_history = True
            kodi_log(f'TRAKT OUTBOX: flushed {kind} for {entry.get("content_id")}', 2)
            continue

        # Errores permanentes (ej. payload inválido 400/404/422) se descartan tras registrar
        if status in (400, 404, 422):
            kodi_log(f'TRAKT OUTBOX: dropping invalid {kind} ({status}) for {entry.get("content_id")}', 2)
            continue

        # Error de red / timeout / 429 / 5xx -> conservar y parar este ciclo para no saturar
        entry['attempts'] = attempts + 1
        remaining.append(entry)
        if status is None or status >= 500 or status == 429:
            network_failed = True

    with _OUTBOX_LOCK:
        _write_queue_unlocked(path, remaining)

    if synced_count > 0:
        try:
            from tmdbhelper.lib.addon.consts import LASTACTIVITIES_DATA
            get_property(LASTACTIVITIES_DATA, clear_property=True)
            get_property('TMDbHelper.RefreshLastActivities', set_property='1')
        except Exception:
            pass
        if synced_history:
            try:
                from tmdbhelper.lib.sync.invalidator import SyncInvalidator
                inv = SyncInvalidator('watchedprogress')
                inv.notification = False
                inv.run(sync=True)
            except Exception:
                pass
    return synced_count
