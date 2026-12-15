import os, time, xbmc, xbmcgui
from threading import Thread, Lock
from modules.MDbList import MDbListAPI
import json

logger = xbmc.log
empty_ratings = {
    "metascore": "",
    "tomatoMeter": "",
    "tomatoUserMeter": "",
    "tomatoImage": "",
    "imdbRating": "",
    "popularRating": "",
    "tmdbRating": "",
}


class RatingsService(xbmc.Monitor):
    def __init__(self):
        xbmc.Monitor.__init__(self)
        self.mdblist_api = MDbListAPI
        self.last_set_imdb_id = None
        self._props_cleared = False
        self._inflight = set()
        self._inflight_lock = Lock()
        self._mem_cache = {}
        self.window = xbmcgui.Window
        self.get_window_id = xbmcgui.getCurrentWindowId
        self.get_infolabel = xbmc.getInfoLabel
        self.get_visibility = xbmc.getCondVisibility

    def onNotification(self, sender, method, data):
        if sender == "xbmc":
            if method in ("GUI.OnScreensaverActivated", "System.OnSleep"):
                self.window(self.get_window_id()).setProperty("pause_services", "true")
                logger("###FENtastic: Device is Asleep, PAUSING Ratings Service", 1)
            elif method in ("GUI.OnScreensaverDeactivated", "System.OnWake"):
                self.window(self.get_window_id()).clearProperty("pause_services")
                logger("###FENtastic: Device is Awake, RESUMING Ratings Service", 1)

    def _apply_ratings(self, win, result):
        set_property = win.setProperty
        for k, v in result.items():
            set_property("fentastic.%s" % k, v)
        self._props_cleared = False

    def listitem_monitor(self):
        while not self.abortRequested():
            win_id = self.get_window_id()
            win = self.window(win_id)
            if win.getProperty("pause_services") == "true":
                self.waitForAbort(2)
                continue
            if xbmc.getSkinDir() != "skin.fentastic":
                self.waitForAbort(15)
                continue
            api_key = self.get_infolabel("Skin.String(mdblist_api_key)")
            if not api_key:
                self.waitForAbort(10)
                continue
            if not self.get_visibility(
                "Window.IsVisible(videos) | Window.IsVisible(home) | Window.IsVisible(11121)"
            ):
                self.waitForAbort(2)
                continue
            if self.get_visibility("Container.Scrolling"):
                self.waitForAbort(0.2)
                continue
            if self.get_visibility("Skin.HasSetting(TrailerPlaying)"):
                self.waitForAbort(3)
                while xbmc.Player().isPlaying():
                    if self.waitForAbort(0.5):
                        break
                xbmc.executebuiltin("Skin.ToggleSetting(TrailerPlaying)")
                self.waitForAbort(0.2)
                continue
            imdb_id = self.get_infolabel("ListItem.IMDBNumber")
            if not imdb_id or not imdb_id.startswith("tt"):
                if not self._props_cleared:
                    set_property = win.setProperty
                    for k, v in empty_ratings.items():
                        set_property("fentastic.%s" % k, v)
                    self._props_cleared = True
                self.last_set_imdb_id = None
                self.waitForAbort(0.25)
                continue
            if imdb_id == self.last_set_imdb_id:
                self.waitForAbort(0.25)
                continue
            cached_mem = self._mem_cache.get(imdb_id)
            if cached_mem:
                self._apply_ratings(win, cached_mem)
                self.last_set_imdb_id = imdb_id
                self.waitForAbort(0.25)
                continue
            cached_ratings = win.getProperty(f"fentastic.cachedRatings.{imdb_id}")
            if cached_ratings:
                result = json.loads(cached_ratings)
                self._mem_cache[imdb_id] = result
                self._apply_ratings(win, result)
                self.last_set_imdb_id = imdb_id
                self.waitForAbort(0.25)
                continue
            with self._inflight_lock:
                if imdb_id in self._inflight:
                    self.waitForAbort(0.25)
                    continue
                self._inflight.add(imdb_id)
            self.last_set_imdb_id = imdb_id
            Thread(target=self.set_ratings, args=(api_key, imdb_id, win_id), daemon=True).start()
            self.waitForAbort(0.25)

    def set_ratings(self, api_key, imdb_id, win_id=None):
        api = None
        try:
            api = self.mdblist_api()
            result = api.fetch_info({"imdb_id": imdb_id}, api_key)
            if result:
                if len(self._mem_cache) > 512:
                    self._mem_cache.clear()
                self._mem_cache[imdb_id] = result
                win = self.window(win_id if win_id is not None else self.get_window_id())
                win.setProperty(f"fentastic.cachedRatings.{imdb_id}", json.dumps(result))
                if self.get_infolabel("ListItem.IMDBNumber") == imdb_id:
                    self._apply_ratings(win, result)
        finally:
            if api is not None:
                api.close()
            with self._inflight_lock:
                self._inflight.discard(imdb_id)

    def osd_monitor(self):
        home = self.window(10000)
        home.setProperty("fentastic.osd_service_alive", "true")
        had_video = False
        _osd_tick = None
        _osd_clear = None
        try:
            while not self.abortRequested():
                if home.getProperty("pause_services") == "true" or xbmc.getSkinDir() != "skin.fentastic":
                    self.waitForAbort(2)
                    continue
                if not xbmc.Player().isPlayingVideo() or self.get_visibility("VideoPlayer.Content(LiveTV)"):
                    if had_video:
                        try:
                            if _osd_clear is None:
                                from modules.embuary_info import clear_osd_state as _osd_clear
                            _osd_clear()
                        except Exception:
                            pass
                        had_video = False
                    self.waitForAbort(0.4)
                    continue
                had_video = True
                try:
                    if _osd_tick is None:
                        from modules.embuary_info import osd_service_tick as _osd_tick
                        from modules.embuary_info import clear_osd_state as _osd_clear
                    _osd_tick(self)
                except Exception as e:
                    logger("###FENtastic: osd_monitor error: " + str(e), 2)
                delay = 0.04 if self.get_visibility("Window.IsActive(videoosd)") else 0.25
                self.waitForAbort(delay)
        finally:
            try:
                home.clearProperty("fentastic.osd_service_alive")
            except Exception:
                pass


    def home_widgets_monitor(self):
        from modules.home_widgets import home_widgets_monitor as _home_widgets_monitor

        _home_widgets_monitor(self)


def _cleanup_embuary_cache_later():
    # A los 3 minutos del arranque de Kodi: si embuary_tmdb_cache.db supera 15 MB, borrarlo.
    # La siguiente conexión sqlite lo recrea vacío (CREATE TABLE IF NOT EXISTS en embuary_info).
    mon = xbmc.Monitor()
    if mon.waitForAbort(180):
        return
    try:
        import xbmcvfs

        profile = xbmcvfs.translatePath("special://profile/addon_data/script.fentastic.helper/")
        db_path = os.path.join(profile, "embuary_tmdb_cache.db")
        size = os.path.getsize(db_path) if os.path.exists(db_path) else 0
        if size > 15 * 1024 * 1024:
            for _i in range(5):
                try:
                    os.remove(db_path)
                    for _suffix in ("-wal", "-shm"):
                        try:
                            os.remove(db_path + _suffix)
                        except Exception:
                            pass
                    logger("###FENtastic: embuary_tmdb_cache.db limpiado (%.1f MB > 15 MB)" % (size / 1048576.0), 1)
                    break
                except Exception:
                    time.sleep(1)
    except Exception as e:
        logger("###FENtastic: error limpiando embuary_tmdb_cache.db: " + str(e), 2)


Thread(target=_cleanup_embuary_cache_later, daemon=True).start()

svc = RatingsService()
Thread(target=svc.osd_monitor, daemon=True).start()
Thread(target=svc.home_widgets_monitor, daemon=True).start()

logger("###FENtastic: Ratings Service Started", 1)
svc.listitem_monitor()
logger("###FENtastic: RatingsService Finished", 1)
