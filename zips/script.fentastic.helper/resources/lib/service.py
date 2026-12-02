import xbmc, xbmcgui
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


logger("###FENtastic: Ratings Service Started", 1)
RatingsService().listitem_monitor()
logger("###FENtastic: RatingsService Finished", 1)
