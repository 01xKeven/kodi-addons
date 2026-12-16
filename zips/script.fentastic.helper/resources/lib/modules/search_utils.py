# -*- coding: utf-8 -*-
import xbmc
import xbmcgui
import xbmcvfs
import sys
import sqlite3 as database
from urllib.parse import quote
from urllib.parse import quote_plus

# Variables
MAX_HISTORY_ITEMS = 20

WINDOW_HOME = 10000
WINDOW_SEARCH = 10025
WINDOW_SEARCH_RESULTS = 1121

ADDON_DATA = xbmcvfs.translatePath(
    "special://profile/addon_data/script.fentastic.helper/"
)
DB_PATH = xbmcvfs.translatePath(
    "special://profile/addon_data/script.fentastic.helper/spath_cache.db"
)


class SPaths:
    def __init__(self):
        self._connect_database()

    # -----------------------------------------------------------------
    # Database Helpers
    # -----------------------------------------------------------------
    def _connect_database(self):
        if not xbmcvfs.exists(ADDON_DATA):
            xbmcvfs.mkdir(ADDON_DATA)

        self.dbcon = database.connect(DB_PATH, timeout=20)
        self.dbcur = self.dbcon.cursor()
        self.dbcur.execute(
            "CREATE TABLE IF NOT EXISTS spath ("
            "spath_id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "spath TEXT)"
        )
        self.dbcon.commit()

    def fetch_all_spaths(self):
        return self.dbcur.execute(
            "SELECT spath_id, spath FROM spath ORDER BY spath_id DESC"
        ).fetchall()

    def add_spath(self, term):
        self.dbcur.execute("DELETE FROM spath WHERE spath = ?", (term,))
        self.dbcur.execute("INSERT INTO spath (spath) VALUES (?)", (term,))
        self.dbcon.commit()

    def clear_all(self):
        self.dbcur.execute("DELETE FROM spath")
        self.dbcur.execute("DELETE FROM sqlite_sequence WHERE name='spath'")
        self.dbcon.commit()

    # -----------------------------------------------------------------
    # SEARCH HISTORY
    # -----------------------------------------------------------------
    def apply_search_history_to_skin(self, rows=None):
        if rows is None:
            rows = self.fetch_all_spaths()

        rows = rows[:MAX_HISTORY_ITEMS]

        # Read skin setting
        limit = xbmc.getInfoLabel("Skin.String(searchhistory.limit)")
        try:
            limit = int(limit)
        except ValueError:
            limit = 5  # fallback default

        labels = [term for _, term in rows[:limit]]

        # Populate fixed items
        for i in range(MAX_HISTORY_ITEMS):
            slot = i + 1
            if i < len(labels):
                xbmc.executebuiltin(
                    f"Skin.SetString(SearchHistory.{slot},{labels[i]})"
                )
            else:
                xbmc.executebuiltin(f"Skin.Reset(SearchHistory.{slot})")

        xbmc.executebuiltin(
            f"Skin.SetString(SearchHistoryCount,{len(labels)})"
        )

    # -----------------------------------------------------------------
    # SEARCH TOOLS
    # -----------------------------------------------------------------
    def open_search_window(self):
        # Only the Open Search Window behavior restores the latest search.
        # Other search behaviors retain their existing handling.
        restore_last = (
            not xbmc.getCondVisibility('Skin.HasSetting(DefaultSearchWindowBehavior)')
            and not xbmc.getCondVisibility('Skin.HasSetting(NoSearchResultsWindow)')
        )
        rows = self.fetch_all_spaths()
        self.apply_search_history_to_skin(rows)
        latest = rows[0][1].strip() if restore_last and rows else ''

        xbmc.executebuiltin('Skin.Reset(SearchInput)')
        xbmc.executebuiltin('Skin.Reset(SearchInputEncoded)')
        xbmc.executebuiltin('Skin.SetString(SearchInputTraktEncoded,none)')
        xbmc.executebuiltin('ClearProperty(fentastic.results,1121)')

        if latest:
            encoded = quote(latest)
            xbmc.executebuiltin(f'Skin.SetString(SearchInput,{latest})')
            xbmc.executebuiltin(f'Skin.SetString(SearchInputEncoded,{encoded})')
            xbmc.executebuiltin(f'Skin.SetString(SearchInputTraktEncoded,{encoded})')
            xbmc.executebuiltin('SetProperty(fentastic.results,1,1121)')

        xbmc.executebuiltin('Skin.Reset(SearchBusy)')
        xbmc.executebuiltin('ActivateWindow(1121)')
        xbmc.sleep(150)
        if rows:
            xbmc.executebuiltin('SetFocus(9000)')
        else:
            xbmc.executebuiltin('SetFocus(27400)')


    def search_input(self, search_term=None):
        if not search_term or not search_term.strip():
            title = ("Buscar" if xbmcgui.getCurrentWindowId() == WINDOW_HOME else "Nueva búsqueda")
            kb = xbmc.Keyboard("", title)
            kb.doModal()
            if not kb.isConfirmed():
                return
            search_term = kb.getText().strip()
            if not search_term:
                return

        search_term = search_term.strip()
        encoded = quote(search_term)
        already_open = xbmcgui.getCurrentWindowId() in (WINDOW_SEARCH_RESULTS, 11121)

        # Save history & set search strings BEFORE opening/updating results
        self.add_spath(search_term)
        self.apply_search_history_to_skin()

        xbmc.executebuiltin("Skin.Reset(SearchBusy)")
        xbmc.executebuiltin(f"Skin.SetString(SearchInput,{search_term})")
        if already_open:
            # Briefly toggle SearchInputEncoded so Kodi cleanly reloads even repeat queries
            xbmc.executebuiltin("Skin.Reset(SearchInputEncoded)")
            xbmc.sleep(50)
        xbmc.executebuiltin(f"Skin.SetString(SearchInputEncoded,{encoded})")
        xbmc.executebuiltin(f"Skin.SetString(SearchInputTraktEncoded,{encoded})")

        # Open results window if needed
        if not already_open:
            xbmc.executebuiltin(f"ActivateWindow({WINDOW_SEARCH_RESULTS})")
            xbmc.sleep(150)

        for prop in (
            "fentastic.27017.path",
            "fentastic.27017.label",
            "fentastic.27018.path",
            "fentastic.27018.label",
            "fentastic.27019.path",
            "fentastic.27019.label",
        ):
            xbmc.executebuiltin(f"ClearProperty({prop},1121)")

        xbmc.executebuiltin("SetProperty(fentastic.results,1,1121)")

        # Focus search history list so user can navigate immediately while rows load
        xbmc.sleep(50)
        xbmc.executebuiltin("SetFocus(9000)")

    def re_search(self):
        term = ""

        # RunScript arguments are comma-separated
        for arg in sys.argv:
            if arg.startswith("query="):
                term = arg.replace("query=", "", 1)
                break

        if not term:
            xbmc.log("FENtastic+: re_search called with empty query", xbmc.LOGWARNING)
            return

        self.search_input(term)

    def search_from_history(self):
        query = ''

        for arg in sys.argv:
            if arg.startswith('query='):
                query = arg.replace('query=', '', 1).strip()
                break

        if not query:
            xbmc.log('FENtastic+: search_from_history called with empty query', xbmc.LOGWARNING)
            return

        self.search_input(query)
        
    def run_last_search(self):
        search_term = xbmc.getInfoLabel('Skin.String(SearchInput)')

        if not search_term:
            xbmc.executebuiltin('RunScript(script.fentastic.helper,mode=search_input)')
            return

        # Reopen the search results window using the existing SearchInput/SearchInputEncoded
        xbmc.executebuiltin('Skin.Reset(SearchBusy)')
        xbmc.executebuiltin('ActivateWindow(1121)')

    def change_search_provider(self):
        providers = [
            ('0', 'TMDb Helper', 'plugin.video.themoviedb.helper'),
            ('1', 'Fen Light', 'plugin.video.fenlight'),
            ('2', 'Umbrella', 'plugin.video.umbrella'),
            ('3', 'POV', 'plugin.video.pov'),
            ('4', 'The Gears', 'plugin.video.gears'),
            ('5', 'Red Light', 'plugin.video.redlight'),
        ]

        installed = [
            (pid, name, addon_id)
            for pid, name, addon_id in providers
            if xbmc.getCondVisibility(
                'System.HasAddon({0})'.format(addon_id)
            )
        ]

        if not installed:
            xbmcgui.Dialog().notification(
                'FENtastic',
                'No hay proveedores de búsqueda instalados'
            )
            return

        current = xbmc.getInfoLabel(
            'Skin.String(current_search_provider)'
        )

        labels = [name for pid, name, addon_id in installed]

        preselect = 0
        for idx, (pid, name, addon_id) in enumerate(installed):
            if pid == current:
                preselect = idx
                break

        choice = xbmcgui.Dialog().select(
            'Elegir proveedor de búsqueda',
            labels,
            preselect=preselect
        )

        if choice < 0:
            return

        provider_id, provider_name, addon_id = installed[choice]

        # No change
        if provider_id == current:
            return

        # Set provider
        xbmc.executebuiltin(
            'Skin.SetString(current_search_provider,{0})'
            .format(provider_id)
        )

        # Close SearchResults window
        xbmc.executebuiltin('ActivateWindow(home)')

        # Run last search term again with new provider
        self.run_last_search()

        
    def remove_all_spaths(self):    # Clear search history
        dialog = xbmcgui.Dialog()
        if not dialog.yesno("FENtastic","¿Seguro que quieres borrar todo el historial de búsqueda?"):
            return

        self.clear_all()
        self.apply_search_history_to_skin([])

        xbmc.executebuiltin("ClearProperty(fentastic.results,1121)")
        xbmc.executebuiltin("Skin.SetString(SearchHistoryCount,0)")
        xbmc.executebuiltin("Skin.Reset(SearchInput)")
        xbmc.executebuiltin("Skin.Reset(SearchInputEncoded)")
        xbmc.executebuiltin("Skin.SetString(SearchInputTraktEncoded,none)")

        # Exit search UI entirely
        xbmc.executebuiltin("ActivateWindow(home)")

    def _prompt_tmdb_search(self, title, plugin_url_template):
        kb = xbmc.Keyboard("", title)
        kb.doModal()
        if not kb.isConfirmed():
            return
        term = kb.getText().strip()
        if not term:
            return
        encoded = quote(term)
        target_url = plugin_url_template.format(query=encoded)
        xbmc.executebuiltin(f'ActivateWindow(10025,"{target_url}",return)')

    def search_studios(self):
        self._prompt_tmdb_search(
            "Buscar estudios / productoras",
            "plugin://plugin.video.themoviedb.helper/?info=search&tmdb_type=company&query={query}",
        )

    def search_actors(self):
        self._prompt_tmdb_search(
            "Buscar actores / actrices",
            "plugin://plugin.video.themoviedb.helper/?info=search&tmdb_type=person&query={query}",
        )

    def search_trakt_lists(self):
        provider = xbmc.getInfoLabel("Skin.String(current_search_provider)") or "0"
        if provider == "0":
            self._prompt_tmdb_search(
                "Buscar listas de Trakt",
                "plugin://plugin.video.themoviedb.helper/?info=trakt_searchlists&tmdb_type=both&query={query}",
            )
            return
        fallback_urls = {
            "1": "plugin://plugin.video.fenlight/?&mode=navigator.my_content&name=My%20Lists",
            "2": "plugin://plugin.video.umbrella/?action=trakt_Navigator",
            "3": "plugin://plugin.video.pov/?mode=navigator.my_content&name=32454",
            "4": "plugin://plugin.video.gears/?&mode=navigator.my_content&name=My%20Lists",
            "5": "plugin://plugin.video.redlight/?&mode=navigator.my_content&name=My%20Lists",
        }
        url = fallback_urls.get(provider, fallback_urls["1"])
        xbmc.executebuiltin(f'ActivateWindow(10025,"{url}",return)')
