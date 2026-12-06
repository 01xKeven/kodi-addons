import os
import time
import threading
import xbmc
import xbmcgui
from xbmcgui import WindowXMLDialog, Dialog, NOTIFICATION_INFO, NOTIFICATION_WARNING
from jurialmunkey.parser import try_int
from jurialmunkey.window import get_property
from tmdbhelper.lib.addon.plugin import ADDONPATH, get_localized, get_setting
from tmdbhelper.lib.addon.logger import kodi_log


class TraktRatingDialog(WindowXMLDialog):
    buttons = {
        11030: 1,
        11031: 2,
        11032: 3,
        11033: 4,
        11034: 5,
        11035: 6,
        11036: 7,
        11037: 8,
        11038: 9,
        11039: 10,
    }

    focus_labels = {
        11030: 32601,
        11031: 32602,
        11032: 32603,
        11033: 32604,
        11034: 32605,
        11035: 32606,
        11036: 32607,
        11037: 32608,
        11038: 32609,
        11039: 32610,
    }

    def __new__(cls, xml_file, resource_path, item_title='', default_rating=6):
        return super().__new__(cls, xml_file, resource_path, 'default', '720p')

    def __init__(self, xml_file, resource_path, item_title='', default_rating=6):
        self.item_title = item_title
        self.rating = None
        self.default_rating = default_rating
        self._closed = False
        self._is_android = bool(xbmc.getCondVisibility('System.Platform.Android'))
        self._last_focus_id = 11029 + max(1, min(10, default_rating))
        self._last_heart_id = self._last_focus_id
        self._has_moved = False
        self._move_ts = 0.0
        media_dir = os.path.join(ADDONPATH, 'resources', 'skins', 'default', 'media')
        self._tex_empty = os.path.join(media_dir, 'heart_empty.png')
        self._tex_half = os.path.join(media_dir, 'heart_half.png')
        self._tex_full = os.path.join(media_dir, 'heart_full.png')
        self._cached_labels = {
            cid: f'{self.buttons[cid] / 2.0:g}/5 - {get_localized(sid)}'
            for cid, sid in self.focus_labels.items()
        }

    def _update_hearts(self, step):
        for k in range(5):
            full_step = 2 * k + 2
            half_step = 2 * k + 1
            if step >= full_step:
                tex = self._tex_full
            elif step == half_step:
                tex = self._tex_half
            else:
                tex = self._tex_empty
            self.getControl(12001 + k).setImage(tex)

    def _step_selection(self, delta):
        nxt = max(11030, min(11039, self._last_heart_id + delta))
        self._last_heart_id = nxt
        self._last_focus_id = nxt
        self._has_moved = True
        self._move_ts = time.monotonic()
        self._update_hearts(self.buttons[nxt])
        self.getControl(10013).setLabel(f'{self._cached_labels[nxt]} (3s)')
        self.setFocusId(nxt)

    def _focus_guard_loop(self):
        monitor = xbmc.Monitor()
        while not self._closed and not monitor.abortRequested():
            if monitor.waitForAbort(0.25):
                break
            if self._closed:
                break

            if self._is_android and self._has_moved and self._last_focus_id in self.buttons:
                elapsed = time.monotonic() - self._move_ts
                remaining = 3.0 - elapsed
                if remaining <= 0:
                    self.rating = self.buttons[self._last_heart_id]
                    self.close()
                    break
                sec_left = int(remaining) + 1
                try:
                    self.getControl(10013).setLabel(f'{self._cached_labels[self._last_heart_id]} ({sec_left}s)')
                except Exception:
                    pass

            try:
                cur_id = self.getFocusId()
                if cur_id not in self.buttons and cur_id not in (10014, 10020, 10021):
                    self.setFocusId(self._last_focus_id)
            except Exception:
                try:
                    self.setFocusId(self._last_focus_id)
                except Exception:
                    pass
        del monitor

    def onInit(self):
        self.getControl(10012).setLabel(self.item_title)
        step = max(1, min(10, self.default_rating))
        rate_id = 11029 + step
        self._last_focus_id = rate_id
        self._last_heart_id = rate_id
        self._has_moved = False
        self._update_hearts(step)
        self.getControl(10013).setLabel(self._cached_labels.get(rate_id, ''))
        self.setFocusId(rate_id)
        threading.Thread(target=self._focus_guard_loop, daemon=True).start()

    def close(self):
        self._closed = True
        super().close()

    def onClick(self, control_id):
        if control_id == 10014:
            self.rating = None
            self.close()
        elif control_id == 10020:
            self._step_selection(-1)
        elif control_id == 10021:
            self._step_selection(1)
        elif control_id in self.buttons:
            self.rating = self.buttons[control_id]
            self.close()

    def onFocus(self, control_id):
        if control_id in self.buttons:
            if control_id != self._last_heart_id:
                self._has_moved = True
                self._move_ts = time.monotonic()
            self._last_heart_id = control_id
            self._last_focus_id = control_id
            step = self.buttons[control_id]
            self._update_hearts(step)
            if self._is_android and self._has_moved:
                self.getControl(10013).setLabel(f'{self._cached_labels[control_id]} (3s)')
            else:
                self.getControl(10013).setLabel(self._cached_labels[control_id])
        elif control_id == 10014:
            self._last_focus_id = 10014
            self._has_moved = False
            self.getControl(10013).setLabel('')
        elif control_id in (10020, 10021):
            self._last_focus_id = control_id

    def onAction(self, action):
        action_id = action.getId()
        if action_id in (
            getattr(xbmcgui, 'ACTION_PREVIOUS_MENU', 10),
            getattr(xbmcgui, 'ACTION_NAV_BACK', 92),
        ):
            self.rating = None
            self.close()
            return
        swipe_left = getattr(xbmcgui, 'ACTION_GESTURE_SWIPE_LEFT', 511)
        swipe_right = getattr(xbmcgui, 'ACTION_GESTURE_SWIPE_RIGHT', 512)
        if action_id in (swipe_left, swipe_right):
            self._step_selection(-1 if action_id == swipe_left else 1)
            return
        super().onAction(action)


def _format_item_title(item, tmdb_type, tmdb_id, season, episode):
    from tmdbhelper.lib.items.database.listitem import ListItemDetails
    details = item.item_details or {}
    infolabels = details.get('infolabels') or {}
    if tmdb_type == 'tv' and season and episode:
        tvshow = infolabels.get('tvshowtitle') or ''
        if not tvshow:
            show_details = ListItemDetails().get_item('tv', tmdb_id) or {}
            tvshow = (show_details.get('infolabels') or {}).get('title') or show_details.get('label') or ''
        ep_title = infolabels.get('title') or details.get('label') or ''
        if tvshow and ep_title:
            return f'{tvshow} · {try_int(season)}x{try_int(episode):02d} · {ep_title}'
        if tvshow:
            return f'{tvshow} · {try_int(season)}x{try_int(episode):02d}'
        if ep_title:
            return f'{try_int(season)}x{try_int(episode):02d} · {ep_title}'
    return item.item_name or details.get('label') or ''


def rate_after_watching(tmdb_type, tmdb_id, season=None, episode=None, trakt_api=None, imdb_id=None, tvdb_id=None, still_playing_check=None):
    if not get_property('TraktIsAuth', is_type=float) or not get_setting('trakt_token', 'str'):
        return False
    if get_property('TraktRatingOpen'):
        return False
    if still_playing_check and still_playing_check():
        return False

    from tmdbhelper.lib.script.sync.trakt.rating import ItemRating

    item = ItemRating(
        tmdb_type=tmdb_type,
        tmdb_id=tmdb_id,
        season=season or None,
        episode=episode or None,
    )
    if not item.is_allowed_type:
        return False

    item_title = _format_item_title(item, tmdb_type, tmdb_id, season, episode) or f'{tmdb_type}.{tmdb_id}'

    default_rating = 6
    try:
        if item.sync_value:
            existing_rating = try_int(item.sync_value)
            if 1 <= existing_rating <= 10:
                default_rating = existing_rating
            existing_score = existing_rating / 2.0
            kodi_log(f'SCROBBLER: [Trakt Rate] Already rated ({item.sync_value}): {tmdb_type}.{tmdb_id}', 2)
            Dialog().notification(f'{get_localized(32614)} ({existing_score:g}/5)', item_title, NOTIFICATION_INFO, 4000)
    except Exception as exc:
        kodi_log(f'SCROBBLER: [Trakt Rate] sync_value lookup failed: {exc}', 2)

    if still_playing_check and still_playing_check():
        return False

    get_property('TraktRatingOpen', set_property='1')
    gui = TraktRatingDialog(
        'script-tmdbhelper-trakt_rating.xml',
        ADDONPATH,
        item_title=item_title,
        default_rating=default_rating,
    )
    try:
        gui.doModal()
    finally:
        gui._closed = True
        get_property('TraktRatingOpen', clear_property=True)
    rating = gui.rating
    del gui

    if not rating:
        return False

    def _submit_rating():
        resp = None
        try:
            if item.sync_item:
                item.sync_item['rating'] = rating
                resp = item.set_rating(rating)
            else:
                api = trakt_api
                if api is None:
                    from tmdbhelper.lib.api.trakt.api import TraktAPI
                    api = TraktAPI()
                if tmdb_type == 'movie':
                    postdata = {'movies': [{'ids': {'tmdb': try_int(tmdb_id)}, 'rating': rating}]}
                else:
                    postdata = {
                        'shows': [{
                            'ids': {'tmdb': try_int(tmdb_id)},
                            'seasons': [{'number': try_int(season), 'episodes': [{'number': try_int(episode), 'rating': rating}]}]
                        }]
                    }
                resp = api.post_response('sync', 'ratings', postdata=postdata)
        except Exception as exc:
            kodi_log(f'SCROBBLER: [Trakt Rate] Error submitting rating: {exc}', 1)

        if resp is not None and getattr(resp, 'status_code', None) in (200, 201, 204):
            try:
                item.syncdata.reset_lastactivities()
            except Exception:
                pass
            score = rating / 2.0
            Dialog().notification(f'{get_localized(32611)} ({score:g}/5)', item_title, NOTIFICATION_INFO, 4000)
        else:
            status = getattr(resp, 'status_code', None) if resp is not None else None
            queued = False
            if status is None or status >= 500 or status == 429:
                try:
                    from tmdbhelper.lib.monitor.trakt_outbox import enqueue_rating
                    queued = enqueue_rating(
                        tmdb_type=tmdb_type,
                        tmdb_id=tmdb_id,
                        rating=rating,
                        season=season,
                        episode=episode,
                        label=item_title,
                    )
                except Exception:
                    queued = False
            if queued:
                score = rating / 2.0
                Dialog().notification(f'Trakt offline ({score:g}/5 pendiente)', item_title, NOTIFICATION_INFO, 4000)
            else:
                Dialog().notification(get_localized(32612), item_title, NOTIFICATION_WARNING, 4000)

    threading.Thread(target=_submit_rating, daemon=True).start()
    return True
