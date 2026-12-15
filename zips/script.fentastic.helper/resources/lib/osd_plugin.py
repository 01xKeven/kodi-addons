# -*- coding: utf-8 -*-
import json
import sys
from urllib.parse import parse_qsl
import xbmcgui
import xbmcplugin


def _build_cast_items(rows):
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row.get("name") or ""
        role = row.get("character") or ""
        pid = str(row.get("id") or "")
        thumb = row.get("thumb") or ""
        path = "plugin://script.fentastic.helper/?mode=osd_item&type=person&tmdb_id=%s" % pid
        li = xbmcgui.ListItem(label=name, label2=role, path=path, offscreen=True)
        li.setProperty("role", role)
        li.setProperty("id", pid)
        li.setProperty("tmdb_id", pid)
        li.setProperty("call", "person")
        if thumb:
            li.setArt({"icon": "DefaultActor.png", "thumb": thumb, "poster": thumb})
        else:
            li.setArt({"icon": "DefaultActor.png"})
        out.append((path, li, False))
    return out


def _build_collection_items(rows):
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = row.get("title") or ""
        year = row.get("year") or ""
        pid = str(row.get("id") or "")
        poster = row.get("poster") or ""
        path = "plugin://script.fentastic.helper/?mode=osd_item&type=movie&tmdb_id=%s" % pid
        li = xbmcgui.ListItem(label=title, label2=year, path=path, offscreen=True)
        li.setProperty("id", pid)
        li.setProperty("tmdb_id", pid)
        li.setProperty("call", "movie")
        if poster:
            li.setArt({"icon": "DefaultMovies.png", "poster": poster, "thumb": poster})
        else:
            li.setArt({"icon": "DefaultMovies.png"})
        out.append((path, li, False))
    return out


def main():
    try:
        handle = int(sys.argv[1])
    except Exception:
        return
    query_str = sys.argv[2].lstrip("?") if len(sys.argv) > 2 else ""
    params = dict(parse_qsl(query_str, keep_blank_values=True))
    mode = params.get("mode") or ""
    home = xbmcgui.Window(10000)

    items = []
    try:
        if mode == "osd_cast":
            raw = home.getProperty("fentastic.osd_cast_json") or ""
            if raw:
                items = _build_cast_items(json.loads(raw))
        elif mode == "osd_collection":
            raw = home.getProperty("fentastic.osd_collection_json") or ""
            if raw:
                items = _build_collection_items(json.loads(raw))
    except Exception:
        items = []

    if items:
        xbmcplugin.addDirectoryItems(handle, items, len(items))
    xbmcplugin.endOfDirectory(handle, succeeded=True, cacheToDisc=False)


if __name__ == "__main__":
    main()
