import os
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
        self._last_focus_id = 11029 + max(1, min(10, default_rating))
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

    def _focus_guard_loop(self):
        monitor = xbmc.Monitor()
        while not self._closed and not monitor.abortRequested():
            if monitor.waitForAbort(0.25):
                break
            if self._closed:
                break
            try:
                cur_id = self.getFocusId()
                if cur_id not in self.buttons and cur_id != 10014:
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
        elif control_id in self.buttons:
            self.rating = self.buttons[control_id]
            self.close()

    def onFocus(self, control_id):
        if control_id in self.buttons:
            self._last_focus_id = control_id
            step = self.buttons[control_id]
            self._update_hearts(step)
            self.getControl(10013).setLabel(self._cached_labels[control_id])
        elif control_id == 10014:
            self._last_focus_id = 10014
            self.getControl(10013).setLabel('')
        else:
            self.getControl(10013).setLabel('')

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
            try:
                cur_id = self.getFocusId()
            except Exception:
                cur_id = self._last_focus_id
            if cur_id not in self.buttons:
                cur_id = self._last_focus_id if self._last_focus_id in self.buttons else 11035
            nxt = max(11030, cur_id - 1) if action_id == swipe_left else min(11039, cur_id + 1)
            self.setFocusId(nxt)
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


def rate_after_watching(tmdb_type, tmdb_id, season=None, episode=None, trakt_api=None, imdb_id=None, tvdb_id=None):
    if not get_property('TraktIsAuth', is_type=float) or not get_setting('trakt_token', 'str'):
        return
    if trakt_api is not None and not getattr(trakt_api, 'is_authorized', False):
        return
    if get_property('TraktRatingOpen'):
        return

    from tmdbhelper.lib.script.sync.trakt.rating import ItemRating

    item = ItemRating(
        tmdb_type=tmdb_type,
        tmdb_id=tmdb_id,
        season=season or None,
        episode=episode or None,
    )
    if not item.is_allowed_type:
        return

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
        return

    response = None
    try:
        if item.sync_item:
            item.sync_item['rating'] = rating
            response = item.set_rating(rating)
        elif trakt_api:
            if tmdb_type == 'movie':
                postdata = {'movies': [{'ids': {'tmdb': try_int(tmdb_id)}, 'rating': rating}]}
            else:
                postdata = {
                    'shows': [{
                        'ids': {'tmdb': try_int(tmdb_id)},
                        'seasons': [{'number': try_int(season), 'episodes': [{'number': try_int(episode), 'rating': rating}]}]
                    }]
                }
            response = trakt_api.post_response('sync', 'ratings', postdata=postdata)
    except Exception as exc:
        kodi_log(f'SCROBBLER: [Trakt Rate] Error submitting rating: {exc}', 1)

    if response is not None and getattr(response, 'status_code', None) in (200, 201, 204):
        try:
            item.syncdata.reset_lastactivities()
        except Exception:
            pass
        score = rating / 2.0
        Dialog().notification(f'{get_localized(32611)} ({score:g}/5)', item_title, NOTIFICATION_INFO, 4000)
    else:
        Dialog().notification(get_localized(32612), item_title, NOTIFICATION_WARNING, 4000)
