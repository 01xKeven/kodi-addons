# -*- coding: utf-8 -*-
import os
import re

import xbmc
import xbmcgui
import xbmcvfs


MENU_ITEMS = {
	"FENtasticMainMenuMovies": ("Películas", "!Skin.HasSetting(HomeMenuNoMoviesButton)"),
	"FENtasticMainMenuTVShows": ("Series", "!Skin.HasSetting(HomeMenuNoTVShowsButton)"),
	"FENtasticMainMenuCustom1": ("Personalizado 1", "!Skin.HasSetting(HomeMenuNoCustom1Button)"),
	"FENtasticMainMenuCustom2": ("Personalizado 2", "!Skin.HasSetting(HomeMenuNoCustom2Button)"),
	"FENtasticMainMenuCustom3": ("Personalizado 3", "!Skin.HasSetting(HomeMenuNoCustom3Button)"),
	"FENtasticMainMenuCustom4": ("Personalizado 4", "!Skin.HasSetting(HomeMenuNoCustom4Button)"),
	"FENtasticMainMenuCustom5": ("Personalizado 5", "!Skin.HasSetting(HomeMenuNoCustom5Button)"),
	"FENtasticMainMenuCustom6": ("Personalizado 6", "!Skin.HasSetting(HomeMenuNoCustom6Button)"),
	"FENtasticMainMenuMusic": ("Música", "!Skin.HasSetting(HomeMenuNoMusicButton)"),
	"FENtasticMainMenuDisc": ("Disco", "System.HasMediaDVD"),
	"FENtasticMainMenuMusicVideos": ("Vídeos musicales", "!Skin.HasSetting(HomeMenuNoMusicVideoButton)"),
	"FENtasticMainMenuLiveTV": ("TV en vivo", "!Skin.HasSetting(HomeMenuNoTVButton)"),
	"FENtasticMainMenuRadio": ("Radio", "!Skin.HasSetting(HomeMenuNoRadioButton)"),
	"FENtasticMainMenuGames": ("Juegos", "System.GetBool(gamesgeneral.enable) + !Skin.HasSetting(HomeMenuNoGamesButton)"),
	"FENtasticMainMenuAddons": ("Add-ons", "!Skin.HasSetting(HomeMenuNoProgramsButton)"),
	"FENtasticMainMenuPictures": ("Imágenes", "!Skin.HasSetting(HomeMenuNoPicturesButton)"),
	"FENtasticMainMenuVideos": ("Vídeos", "!Skin.HasSetting(HomeMenuNoVideosButton)"),
	"FENtasticMainMenuFavourites": ("Favoritos", "!Skin.HasSetting(HomeMenuNoFavButton)"),
	"FENtasticMainMenuWeather": ("El tiempo", "!Skin.HasSetting(HomeMenuNoWeatherButton)"),
}

DEFAULT_MENU_ORDER = (
	"FENtasticMainMenuMovies",
	"FENtasticMainMenuTVShows",
	"FENtasticMainMenuCustom3",
	"FENtasticMainMenuCustom2",
	"FENtasticMainMenuCustom1",
	"FENtasticMainMenuCustom4",
	"FENtasticMainMenuCustom5",
	"FENtasticMainMenuCustom6",
	"FENtasticMainMenuMusic",
	"FENtasticMainMenuDisc",
	"FENtasticMainMenuMusicVideos",
	"FENtasticMainMenuLiveTV",
	"FENtasticMainMenuRadio",
	"FENtasticMainMenuGames",
	"FENtasticMainMenuAddons",
	"FENtasticMainMenuPictures",
	"FENtasticMainMenuVideos",
	"FENtasticMainMenuFavourites",
	"FENtasticMainMenuWeather",
)

MENU_BLOCK_RE = re.compile(r'(?P<indent>^[\t ]*)<include name="FENtasticMainMenuItems">\s*(?P<content>.*?)\s*</include>', re.MULTILINE | re.DOTALL,)
INCLUDE_RE = re.compile(r'<include content="([^"]+)"/>')
LABEL_RE = re.compile(r"<label>(.*?)</label>", re.IGNORECASE | re.DOTALL)

CONFIGURABLE_MENU_TYPES = (
	("Películas", "movie", "FENtasticMainMenuMovies"),
	("Series", "tvshow", "FENtasticMainMenuTVShows"),
	("Personalizado 1", "custom1", "FENtasticMainMenuCustom1"),
	("Personalizado 2", "custom2", "FENtasticMainMenuCustom2"),
	("Personalizado 3", "custom3", "FENtasticMainMenuCustom3"),
	("Personalizado 4", "custom4", "FENtasticMainMenuCustom4"),
	("Personalizado 5", "custom5", "FENtasticMainMenuCustom5"),
	("Personalizado 6", "custom6", "FENtasticMainMenuCustom6"),
)

CONFIGURED_MENU_FILES = {
	"FENtasticMainMenuMovies": "script-fentastic-main_menu_movies.xml",
	"FENtasticMainMenuTVShows": "script-fentastic-main_menu_tvshows.xml",
	"FENtasticMainMenuCustom1": "script-fentastic-main_menu_custom1.xml",
	"FENtasticMainMenuCustom2": "script-fentastic-main_menu_custom2.xml",
	"FENtasticMainMenuCustom3": "script-fentastic-main_menu_custom3.xml",
	"FENtasticMainMenuCustom4": "script-fentastic-main_menu_custom4.xml",
	"FENtasticMainMenuCustom5": "script-fentastic-main_menu_custom5.xml",
	"FENtasticMainMenuCustom6": "script-fentastic-main_menu_custom6.xml",
}


def _menu_file():
	skin_path = xbmcvfs.translatePath("special://skin/")
	return os.path.join(skin_path, "xml", "Includes_MainMenu.xml")


def _menu_block(text):
	match = MENU_BLOCK_RE.search(text)
	if not match:
		raise ValueError("FENtasticMainMenuItems include was not found")
	return match


def _read_order(text):
	match = _menu_block(text)
	order = INCLUDE_RE.findall(match.group("content"))
	return [item for item in order if item in MENU_ITEMS]


def _write_order(path, text, order):
	match = _menu_block(text)
	indent = match.group("indent")
	item_indent = indent + "\t"
	lines = ['%s<include name="FENtasticMainMenuItems">' % indent]
	lines.extend('%s<include content="%s"/>' % (item_indent, item) for item in order)
	lines.append('%s</include>' % indent)
	replacement = "\n".join(lines)
	updated = text[:match.start()] + replacement + text[match.end():]
	with xbmcvfs.File(path, "w") as menu_file:
		menu_file.write(updated)


def _has_configured_menu_item(item):
	filename = CONFIGURED_MENU_FILES.get(item)
	if not filename:
		return True

	path = os.path.join(xbmcvfs.translatePath("special://skin/"), "xml", filename)
	try:
		with xbmcvfs.File(path) as menu_file:
			text = menu_file.read()
	except Exception as exc:
		xbmc.log("FENtastic Helper: Unable to inspect %s: %s" % (filename, exc), xbmc.LOGWARNING)
		return False

	compact = re.sub(r"\s+", "", text).lower()
	if "<item>" not in compact:
		return False
	if "<label>empty</label>" in compact or "<label>vacío</label>" in compact:
		return False
	if "<visible>false</visible>" in compact:
		return False
	return True


def _get_menu_label(item):
	filename = CONFIGURED_MENU_FILES.get(item)
	if not filename:
		return MENU_ITEMS[item][0]

	path = os.path.join(xbmcvfs.translatePath("special://skin/"), "xml", filename)
	try:
		with xbmcvfs.File(path) as menu_file:
			text = menu_file.read()
	except Exception as exc:
		xbmc.log("FENtastic Helper: Unable to read label from %s: %s" % (filename, exc), xbmc.LOGWARNING)
		return MENU_ITEMS[item][0]

	match = LABEL_RE.search(text)
	if not match:
		return MENU_ITEMS[item][0]

	label = match.group(1).strip()
	if not label or label.lower() in ("empty", "vacío"):
		return MENU_ITEMS[item][0]

	return label


def get_eligible_configurable_menu_types():
	configurable_types = {
		item: media_type
		for label, media_type, item in CONFIGURABLE_MENU_TYPES
	}

	try:
		with xbmcvfs.File(_menu_file()) as menu_file:
			menu_order = _read_order(menu_file.read())
	except Exception as exc:
		xbmc.log("FENtastic Helper: Unable to read configurable main menu order: %s" % exc, xbmc.LOGWARNING)
		menu_order = [item for label, media_type, item in CONFIGURABLE_MENU_TYPES]

	return [
		(_get_menu_label(item), configurable_types[item])
		for item in menu_order
		if item in configurable_types
		and xbmc.getCondVisibility(MENU_ITEMS[item][1])
		and _has_configured_menu_item(item)
	]


def _enabled_order(order):
	return [item for item in order if xbmc.getCondVisibility(MENU_ITEMS[item][1]) and _has_configured_menu_item(item)]


def _merge_enabled_order(full_order, enabled_order):
	enabled_items = set(enabled_order)
	enabled_iter = iter(enabled_order)
	return [next(enabled_iter) if item in enabled_items else item for item in full_order]


def _move(order, index, direction):
	target = index + direction
	if target < 0 or target >= len(order):
		return index
	order[index], order[target] = order[target], order[index]
	return target


def _save_and_reload(dialog, path, text, full_order, enabled_order):
	try:
		updated_order = _merge_enabled_order(full_order, enabled_order)
		_write_order(path, text, updated_order)
	except Exception as exc:
		xbmc.log("FENtastic Helper: Unable to save main menu order: %s" % exc, xbmc.LOGERROR)
		dialog.ok("FENtastic", "No se pudo guardar el orden del menú principal.")
		return
	xbmc.executebuiltin("ReloadSkin()")


def manage_main_menu_order():
	dialog = xbmcgui.Dialog()
	path = _menu_file()
	try:
		with xbmcvfs.File(path) as menu_file:
			text = menu_file.read()
		full_order = _read_order(text)
	except Exception as exc:
		xbmc.log("FENtastic Helper: Unable to read main menu order: %s" % exc, xbmc.LOGERROR)
		dialog.ok("FENtastic", "No se pudo leer el archivo de orden del menú principal.")
		return

	if len(full_order) != len(MENU_ITEMS):
		dialog.ok("FENtastic", "El archivo de orden del menú principal está incompleto.")
		return

	enabled_order = _enabled_order(full_order)
	if not enabled_order:
		dialog.ok("FENtastic", "No hay elementos del menú principal activados actualmente.")
		return

	original_enabled_order = list(enabled_order)
	selected = 0
	while True:
		labels = ["%d. %s" % (index + 1, _get_menu_label(item)) for index, item in enumerate(enabled_order)]
		selected = dialog.select("Administrar orden del menú principal", labels, preselect=selected)
		if selected < 0:
			if enabled_order != original_enabled_order:
				_save_and_reload(dialog, path, text, full_order, enabled_order)
			return

		action = dialog.select(_get_menu_label(enabled_order[selected]), ["Subir", "Bajar"])
		if action == 0:
			selected = _move(enabled_order, selected, -1)
		elif action == 1:
			selected = _move(enabled_order, selected, 1)

def reset_main_menu_order(reload_skin=False):
	path = _menu_file()
	try:
		with xbmcvfs.File(path) as menu_file:
			text = menu_file.read()
		current_order = _read_order(text)
		if len(current_order) != len(DEFAULT_MENU_ORDER):
			raise ValueError("Main menu order file is incomplete")
		_write_order(path, text, DEFAULT_MENU_ORDER)
	except Exception as exc:
		xbmc.log("FENtastic Helper: Unable to reset main menu order: %s" % exc, xbmc.LOGERROR)
		return False
	if reload_skin:
		xbmc.executebuiltin("ReloadSkin()")
	return True

