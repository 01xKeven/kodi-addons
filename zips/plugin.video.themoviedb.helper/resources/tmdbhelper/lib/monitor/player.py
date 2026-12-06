from xbmc import Player, Monitor
from jurialmunkey.ftools import cached_property
from tmdbhelper.lib.monitor.images import ImageFunctions
from tmdbhelper.lib.monitor.common import CommonMonitorFunctions
from tmdbhelper.lib.addon.plugin import get_condvisibility, get_infolabel, get_setting
from tmdbhelper.lib.monitor.scrobbler import PlayerScrobbler


class PlayerItem():
    def __init__(self, parent):
        self._parent = parent

    @cached_property
    def baseitem(self):
        if not self._parent.isPlayingVideo():
            return
        item_data = self._parent.lidc.get_item(
            self._parent.tmdb_type,
            self._parent.tmdb_id,
            self._parent.season,
            self._parent.episode)

        try:
            return {
                'listitem': item_data,
                'artwork': item_data['art'],
            }
        except (KeyError, AttributeError, TypeError):
            return {}

    @cached_property
    def details(self):
        if not self.baseitem:
            return {}
        return self.baseitem['listitem']

    @cached_property
    def artwork(self):
        if not self.baseitem:
            return {}
        return self.baseitem['artwork']

    @cached_property
    def meta(self):
        info_tag = self.get_player_info_tag()

        if not info_tag:
            return {}

        meta = {}
        meta['DbId'] = info_tag.getDbId()
        meta['MediaType'] = info_tag.getMediaType()
        meta['Title'] = info_tag.getTitle()
        meta['Year'] = info_tag.getYear()

        if self._parent.isPlayingVideo():
            meta['IMDBNumber'] = info_tag.getIMDBNumber()
            meta['TVShowTitle'] = info_tag.getTVShowTitle()
            meta['Season'] = info_tag.getSeason()
            meta['Episode'] = info_tag.getEpisode()
            meta['UniqueID.tvshow.tmdb'] = info_tag.getUniqueID('tvshow.tmdb')
            meta['UniqueID.tmdb'] = info_tag.getUniqueID('tmdb')

        return meta

    def get_player_info_tag(self):
        if self._parent.isPlayingVideo():
            return self._parent.getVideoInfoTag()
        if self._parent.isPlayingAudio():
            return self._parent.getMusicInfoTag()

    @property
    def dbtype(self):
        return self.meta.get('MediaType')

    @property
    def dbid(self):
        return self.meta.get('DbId')

    @property
    def imdb_id(self):
        return self.meta.get('IMDBNumber')

    @property
    def query(self):
        if self.dbtype == 'episode':
            return self.meta.get('TVShowTitle')
        return self.meta.get('Title')

    @property
    def year(self):
        if self.dbtype == 'episode':
            return
        return self.meta.get('Year')

    @property
    def episode_year(self):
        if self.dbtype != 'episode':
            return
        return self.meta.get('Year')

    @property
    def season(self):
        if self.dbtype != 'episode':
            return
        return self.meta.get('Season')

    @property
    def episode(self):
        if self.dbtype != 'episode':
            return
        return self.meta.get('Episode')

    @property
    def tmdb_type(self):
        if self.dbtype == 'movie':
            return 'movie'
        if self.dbtype == 'episode':
            return 'tv'
        return ''

    @property
    def infolabel_uniqueid_tmdb(self):
        return self.meta.get('UniqueID.tmdb')

    @property
    def infolabel_uniqueid_tvshow_tmdb(self):
        return self.meta.get('UniqueID.tvshow.tmdb')

    @cached_property
    def identifier_id(self):
        from tmdbhelper.lib.query.database.identifier import make_identifier_id
        return make_identifier_id(
            dbtype=f'{self.dbtype}s' if self.dbtype else None,
            query=self.query,
            season=self.season,
            episode=self.episode,
            imdb_id=self.imdb_id,
            year=self.year,
            episode_year=self.episode_year,
            infolabel_uniqueid_tmdb=self.infolabel_uniqueid_tmdb,
            infolabel_uniqueid_tvshow_tmdb=self.infolabel_uniqueid_tvshow_tmdb,
        )

    @cached_property
    def tmdb_id(self):
        identifier_details = self._parent.get_identifier_details(self.identifier_id)
        identifier_details = identifier_details or self._parent.set_identifier_details(
            self.identifier_id,
            self.get_tmdb_id(),
            self.tmdb_type
        )
        if identifier_details:
            # self.tmdb_type = identifier_details.tmdb_type  # TODO: Check if we need this in player like service
            return identifier_details.tmdb_id

    def get_tmdb_id_parent(self):
        if self.dbtype == 'episode':
            return self.infolabel_uniqueid_tvshow_tmdb or self._parent.get_tmdb_id_parent(
                tmdb_id=self.infolabel_uniqueid_tmdb,
                item_type='episode',
                season=self.season,
                episode=self.episode,
            )
        return self.infolabel_uniqueid_tmdb

    def get_tmdb_id(self):
        if self.dbtype in ('episode', 'movie'):
            return self.get_tmdb_id_parent() or self._parent.get_tmdb_id(
                tmdb_type=self.tmdb_type,
                query=self.query,
                imdb_id=self.imdb_id,
                year=self.year,
                episode_year=self.episode_year,
            )

    def get_ratings(self):
        if not self.details:
            return {}
        if not get_setting('use_online_ratings'):
            return {}
        if get_condvisibility("Skin.HasSetting(TMDbHelper.DisableRatings)"):
            return {}
        return self._parent.get_all_ratings(self.tmdb_type, self.tmdb_id, self.season, self.episode) or {}

    def get_artwork(self):
        if not self.details:
            return {}
        if not get_setting('use_online_artwork'):
            return {}
        if get_condvisibility("Skin.HasSetting(TMDbHelper.DisableArtwork)"):
            return {}
        return self.artwork


class PlayerMonitor(Player, CommonMonitorFunctions):
    def __init__(self):
        Player.__init__(self)
        CommonMonitorFunctions.__init__(self)
        self.property_prefix = 'Player'
        self._last_playback_time = 0
        self._last_playback_total = 0
        self._playback_seq = 0
        self._hot_switch_state = None
        self._ticker_thread = None
        self.reset_properties()

    def _start_playback_ticker(self, seq):
        import threading

        def _tick():
            mon = Monitor()
            while not mon.abortRequested() and self._playback_seq == seq:
                if self.isPlayingVideo():
                    self.scrobbler_update()
                if mon.waitForAbort(1):
                    break
            del mon

        self._ticker_thread = threading.Thread(target=_tick, daemon=True)
        self._ticker_thread.start()

    def onAVStarted(self):
        self._playback_seq += 1
        seq = self._playback_seq
        is_hot_same = (
            get_condvisibility("String.IsEqual(Window(Home).Property(BridgeMulti.HotSwitching),true)")
            and not get_condvisibility("String.IsEqual(Window(Home).Property(BridgeMulti.NextEpisodeSwitching),true)")
        )
        if not is_hot_same and not self._hot_switch_state:
            self._last_playback_time = 0
            self._last_playback_total = 0
        self.get_playingitem()
        self._start_playback_ticker(seq)

    def onAVChange(self):
        self.get_playingitem()

    def onPlayBackEnded(self):
        seq = self._playback_seq
        self._playback_seq += 1
        self._hot_switch_state = None
        if self.scrobbler:
            if not self.scrobbler.total_time and self._last_playback_total > 0:
                self.scrobbler.total_time = self._last_playback_total
            tot = float(self.scrobbler.total_time or 0)
            last_t = float(self._last_playback_time or 0)
            if tot > 0:
                # Solo promover EOF a 100% si el video realmente estaba en el tramo final (>=75%);
                # evita falsos 100% cuando un corte de red cierra HLS a mitad de episodio.
                if last_t >= (0.75 * tot):
                    self.scrobbler.current_time = tot
                elif last_t > 0:
                    self.scrobbler.update_time(self.scrobbler.tmdb_type, self.scrobbler.tmdb_id, last_t)
        self.scrobbler_stop(playback_seq=seq)
        self.refresh_mdblist_watched()
        self.reset_properties()

    def onPlayBackStopped(self):
        seq = self._playback_seq
        is_next_ep = get_condvisibility("String.IsEqual(Window(Home).Property(BridgeMulti.NextEpisodeSwitching),true)")
        if get_condvisibility("String.IsEqual(Window(Home).Property(BridgeMulti.HotSwitching),true)") and not is_next_ep:
            if self.scrobbler:
                self._hot_switch_state = {
                    'content_id': self.scrobbler.content_id,
                    'started': self.scrobbler.started,
                    'syncing': self.scrobbler.syncing,
                    'last_time': max(float(self._last_playback_time or 0), float(self.scrobbler.current_time or 0) if self.scrobbler.start_time else 0),
                    'total_time': max(float(self._last_playback_total or 0), float(self.scrobbler.total_time or 0)),
                }
            self._playback_seq += 1
            self.reset_properties()
            return
        self._playback_seq += 1
        self._hot_switch_state = None
        if self.scrobbler:
            if not self.scrobbler.total_time and self._last_playback_total > 0:
                self.scrobbler.total_time = self._last_playback_total
            if not self.isPlayingVideo() and self._last_playback_time > 0:
                self.scrobbler.update_time(self.scrobbler.tmdb_type, self.scrobbler.tmdb_id, self._last_playback_time)
        self.scrobbler_stop(playback_seq=None if is_next_ep else seq, allow_over_next=is_next_ep)
        self.refresh_mdblist_watched()
        self.reset_properties()

    def refresh_mdblist_watched(self):
        if get_setting('sync_source_watched', 'str') != 'MDbList':
            return
        if not get_setting('mdblist_scrobbling'):
            return
        from tmdbhelper.lib.addon.consts import LASTACTIVITIES_DATA
        from tmdbhelper.lib.addon.logger import kodi_log
        from tmdbhelper.lib.addon.tmdate import set_timestamp
        self.get_property(LASTACTIVITIES_DATA, clear_property=True)
        self.get_property('Widgets.Reload', set_property=f'{set_timestamp(0, True)}')
        kodi_log('Sync: invalidated MDbList watched activities after playback', 2)

    def onPlayBackPaused(self):
        self.scrobbler_pause()

    def onPlayBackResumed(self):
        self.scrobbler_start()

    def onPlayBackSeek(self, *args, **kwargs):
        self.wait_for_seek()
        self.scrobbler_start()

    def onPlayBackSeekChapter(self, *args, **kwargs):
        self.wait_for_seek()
        self.scrobbler_start()

    def wait_for_seek(self, offset=1):
        monitor = Monitor()
        monitor.waitForAbort(offset)
        while (
            get_condvisibility("Player.Seeking")
            and not monitor.abortRequested()
        ):
            monitor.waitForAbort(1)
        del monitor

    def reset_player_item(self):
        self.player_item = PlayerItem(self)

    def reset_properties(self):
        self.clear_properties()
        self.clear_artwork()
        self.previous_item = None
        self.current_item = None
        self.playerstring = None
        self.scrobbler = None

    def scrobbler_start(self):
        if not self.scrobbler:
            return
        self.scrobbler.ensure_ids(
            tmdb_type=self.tmdb_type,
            tmdb_id=self.tmdb_id,
            season=self.season,
            episode=self.episode,
            imdb_id=self.imdb_id,
        )
        self.scrobbler_update()
        self.scrobbler.start(self.tmdb_type, self.tmdb_id)

    def scrobbler_pause(self):
        if not self.scrobbler:
            return
        self.scrobbler_update()
        self.scrobbler.pause(self.tmdb_type, self.tmdb_id)

    def scrobbler_stop(self, playback_seq=None, allow_over_next=False):
        if not self.scrobbler:
            return
        self.scrobbler_update()
        if self.isPlayingVideo():
            ttype = self.tmdb_type or self.scrobbler.tmdb_type
            tid = self.tmdb_id or self.scrobbler.tmdb_id
        else:
            ttype = self.scrobbler.tmdb_type
            tid = self.scrobbler.tmdb_id
        if not self.scrobbler.total_time and self._last_playback_total > 0:
            self.scrobbler.total_time = self._last_playback_total
        # Si ya inició otra reproducción (seq distinto), no abrir diálogo salvo cambio explícito a siguiente episodio
        can_prompt_rating = True
        if not allow_over_next and playback_seq is not None and (self._playback_seq - playback_seq) > 1:
            can_prompt_rating = False
        self.scrobbler.stop(
            ttype,
            tid,
            allow_rating_prompt=can_prompt_rating,
            still_playing_check=(lambda: self._playback_seq != (playback_seq + 1)) if (not allow_over_next and playback_seq is not None) else None,
        )

    def scrobbler_sync(self):
        if not self.scrobbler or not self.isPlayingVideo():
            return
        self.scrobbler_update()
        try:
            tot = self.getTotalTime() or self.scrobbler.total_time or 0
            cur = self.getTime() or 0
            if not tot or (cur / tot) < 0.8:
                return
        except ZeroDivisionError:
            return
        self.scrobbler.sync(self.tmdb_type, self.tmdb_id)

    def scrobbler_update(self):
        if not self.scrobbler or not self.isPlayingVideo():
            return
        try:
            cur_time = self.getTime()
            tot_time = self.getTotalTime()
            if cur_time and cur_time > 0:
                self._last_playback_time = cur_time
            if tot_time and tot_time > 0:
                self._last_playback_total = tot_time
                if not self.scrobbler.total_time:
                    self.scrobbler.total_time = tot_time
        except Exception:
            cur_time = self._last_playback_time
        self.scrobbler.update_time(self.tmdb_type, self.tmdb_id, cur_time)

    @cached_property
    def player_item(self):
        return PlayerItem(self)

    @property
    def details(self):
        return self.player_item.details

    @property
    def artwork(self):
        return self.player_item.artwork

    @property
    def dbtype(self):
        return self.player_item.dbtype

    @property
    def dbid(self):
        return self.player_item.dbid

    @property
    def imdb_id(self):
        return self.player_item.imdb_id

    @property
    def query(self):
        return self.player_item.query

    @property
    def year(self):
        return self.player_item.year

    @property
    def season(self):
        return self.player_item.season

    @property
    def episode(self):
        return self.player_item.episode

    @property
    def tmdb_type(self):
        return self.player_item.tmdb_type

    @property
    def tmdb_id(self):
        return self.player_item.tmdb_id

    def get_clearlogo(self):
        art = self.player_item.get_artwork()
        return (
            (
                art.get('clearlogo')
                or art.get('tvshow.clearlogo')
                or get_infolabel('Player.Art(clearlogo)')
                or get_infolabel('Player.Art(artist.clearlogo)')
                or get_infolabel('Player.Art(tvshow.clearlogo)')
            )
            if get_setting('service_prefers_online_clearlogo') else
            (
                get_infolabel('Player.Art(clearlogo)')
                or get_infolabel('Player.Art(artist.clearlogo)')
                or get_infolabel('Player.Art(tvshow.clearlogo)')
                or art.get('clearlogo')
                or art.get('tvshow.clearlogo')
            )

        )

    def update_crop(self):
        if get_condvisibility("!Skin.HasSetting(TMDbHelper.EnableCrop)"):
            return

        clearlogo = self.get_clearlogo()

        if clearlogo != self.previous_clearlogo:
            ImageFunctions(method='crop', is_thread=False, prefix='Player', artwork=clearlogo).run()
            self.previous_clearlogo = clearlogo

    def update_blur(self):
        if get_condvisibility("!Skin.HasSetting(TMDbHelper.EnableBlur)"):
            return

        art = self.player_item.get_artwork()

        fanart = (
            get_infolabel('Player.Art(fanart)')
            or get_infolabel('Player.Art(artist.fanart)')
            or get_infolabel('Player.Art(tvshow.fanart)')
            or art.get('fanart')
            or art.get('tvshow.fanart'))

        poster = (
            get_infolabel('Player.Art(poster)')
            or get_infolabel('Player.Art(artist.poster)')
            or get_infolabel('Player.Art(tvshow.poster)')
            or get_infolabel('Player.Icon')
            or art.get('poster')
            or art.get('tvshow.poster'))

        if poster != self.previous_poster:
            ImageFunctions(method='blur', is_thread=False, prefix='Player.Poster', artwork=poster).run()
            self.previous_poster = poster

        if fanart != self.previous_fanart:
            ImageFunctions(method='blur', is_thread=False, prefix='Player.Fanart', artwork=fanart).run()
            self.previous_fanart = fanart

    def update_artwork(self):
        self.update_crop()
        self.update_blur()

    def clear_artwork(self):
        self.clear_property('CropImage')
        self.clear_property('CropImage.Original')
        self.clear_property('Poster.BlurImage')
        self.clear_property('Poster.BlurImage.Original')
        self.clear_property('Fanart.BlurImage')
        self.clear_property('Fanart.BlurImage.Original')
        self.previous_clearlogo = None
        self.previous_poster = None
        self.previous_fanart = None

    def on_fullscreen(self):
        self.scrobbler_sync()

    def get_playingitem(self):
        # Check that video other than dummy splash video is playing
        try:
            playing_file = self.getPlayingFile() if self.isPlaying() else ''
        except Exception:
            playing_file = ''
        if not playing_file:
            return
        if playing_file.endswith('dummy.mp4'):
            self.reset_properties()
            return

        # Get fresh info tags etc.
        self.reset_player_item()
        self.current_item = (
            self.dbtype,
            self.dbid,
            self.imdb_id,
            self.query,
            self.year,
            self.season,
            self.episode,
        )

        # Avoid resetting the same item
        if self.previous_item and self.current_item == self.previous_item:
            return

        # Update scrobbler
        self.scrobbler_stop()
        tot_time = 0
        try:
            tot_time = self.getTotalTime() or 0
        except Exception:
            tot_time = 0
        if not tot_time and self._hot_switch_state:
            tot_time = self._hot_switch_state.get('total_time', 0)
        self.scrobbler = PlayerScrobbler(total_time=tot_time, trakt_api=self.trakt_api, mdblist_api=self.mdblist_api)
        if self._hot_switch_state:
            hs = self._hot_switch_state
            self._hot_switch_state = None
            self.scrobbler.ensure_ids(
                tmdb_type=self.tmdb_type,
                tmdb_id=self.tmdb_id,
                season=self.season,
                episode=self.episode,
                imdb_id=self.imdb_id,
            )
            if hs.get('content_id') == self.scrobbler.content_id:
                self.scrobbler.started = bool(hs.get('started'))
                self.scrobbler.syncing = bool(hs.get('syncing'))
                if hs.get('last_time'):
                    self.scrobbler.current_time = hs['last_time']
                    self._last_playback_time = hs['last_time']
                if hs.get('total_time'):
                    self._last_playback_total = hs['total_time']

        # Clear properties and store the last cleared item
        self.previous_item = self.current_item
        self.clear_properties()

        # Extra info only for Movies and Episodes. Exit early and only update monitor art for other types. TODO: Maybe get extra PVR info?
        if self.dbtype not in ('movie', 'episode', ):
            self.update_artwork()
            return

        # Update our artwork manipulation cropped logo
        self.update_artwork()

        # Update ratings
        self.set_ratings_properties({'ratings': self.player_item.get_ratings()})

        # Update our properties
        self.set_properties(self.details)

        # Start Trakt trakt_scrobbling. Wait for seek in case of resuming.
        self.wait_for_seek(10)
        self.scrobbler_start()
