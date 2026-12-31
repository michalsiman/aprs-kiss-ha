"""Settings of one station and where the app keeps its files.

Replaces Home Assistant's config entry: a plain dataclass saved as JSON.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

from .aprsis import DEFAULT_PORT as DEFAULT_APRSIS_PORT
from .aprsis import DEFAULT_SERVER as DEFAULT_APRSIS_HOST
from . import adsb, aprs, mapfilter, profiles, roadalert, tracker, trails, watch
from .ax25 import Address

_LOGGER = logging.getLogger(__name__)

APP_NAME = "aprs-kiss"
VERSION = "2.18.3"
# A beta (a pre-release on GitHub, tag vX.Y.Z-beta): betas take the next patch numbers (1.0.1, 1.0.2 …),
# the next stable release a higher minor one (1.1.0), so updating always goes up.
BETA = False
VERSION_LABEL = f"{VERSION} beta" if BETA else VERSION
MIN_BEACON_MINUTES = 10


@dataclass
class Config:
    """Everything the user can set. Field names match the Home Assistant integration."""

    # TNC
    tnc_enabled: bool = True  # off: no TNC at all ("None"), its settings kept for later (APRS-IS only, say)
    connection: str = "tcp"  # a transport registered in connection.py ("direwolf": the sound-card modem)
    direwolf_adevice: str = ""  # Direwolf's ADEVICE ("plughw:1,0"); "" = the system's default sound card
    direwolf_ptt: str = ""  # "" = VOX, "CM108" (the sound card's GPIO), "RTS:/dev/ttyUSB0", "DTR:COM3"
    direwolf_port: int = 8101  # the KISS port of the Direwolf the app starts
    direwolf_path: str = ""  # Direwolf's program; "" = found by itself
    host: str = "127.0.0.1"
    port: int = 8001
    device: str = ""
    baudrate: int = 9600
    txdelay_ms: int = 0  # 0 = leave the TNC's own
    kiss_persistence: int = 0  # KISS p-persistence 1–255 sent to the TNC; 0 = leave the TNC's own
    kiss_slottime_ms: int = 0  # KISS slot time sent to the TNC (10–2550 ms); 0 = leave the TNC's own
    ax25_t2_ms: int = 0  # connected mode: wait this long after the peer's frame before answering; 0 = automatic
    tnc_init: str = ""  # a serial TNC's commands into KISS, one per line (or ";" between): "KISS ON\nRESTART"
    tnc_exit_kiss: bool = False  # disconnecting takes the serial TNC out of KISS again
    kiss_server: str = "off"  # network KISS TNC server: off, rx (frames heard to programs), full (only the server)
    kiss_server_port: int = 8001
    tnc_usb_recover: bool = False  # Raspberry Pi: the TNC gone from USB: reset USB, then restart the Pi
    # Station
    callsign: str = ""
    path: str = "WIDE1-1,WIDE2-1"
    own_paths: str = ""  # digipeater paths the user typed (not in the usual list), ";" between them, newest first
    symbol: str = "/-"
    profiles: str = ""  # up to three SSIDs with their own symbol, JSON (see profiles.py); empty = just the one above
    profile: int = 0  # the active one
    comment: str = ""
    latitude: float | None = None  # our position (Home Assistant's home in the integration)
    longitude: float | None = None
    beacon_minutes: int = 0
    beacon_is: bool = False
    tracker_on: bool = False  # the tracker runs: our GPS position goes out again and again
    tracker_mode: str = "fixed"  # "fixed" every tracker_minutes, or "smart" (SmartBeaconing)
    tracker_minutes: int = 2
    tracker_profile: str = "car"  # smart: walk, bike, car or one of the user's own travel types
    tracker_types: str = ""  # smart: the user's own travel types, JSON (see tracker.py)
    tracker_still_minutes: int = 60  # smart: standing still, once in this many minutes
    tracker_accurate: bool = False  # iOS: full GPS all the time the tracker runs; off, Wi-Fi-class fixes while
    # standing or between beacons (the GPS was over a third of the app's battery use)
    offer_tracker: bool = True  # phone: you seem to be driving with the tracker off - offer to switch it on
    offer_tracker_skip_day: str = ""  # …but not on this day ("2026-11-27"): "Not today" was tapped
    offer_tracker_off: bool = True  # the tracker on and standing for 1.5 hours: offer to switch it off
    road_alerts: bool = False  # while the tracker runs: warn about road incidents ahead…
    meet_alerts: bool = False  # …and about other moving stations ahead…
    road_alert_km: int = 5  # …this far
    tracked_callsigns: str = ""
    # alerts about the tracked callsigns: heard after an hour of silence, within this many km, heard directly
    watch_on_air: bool = False
    watch_near_km: int = 0
    watch_direct: bool = False
    watch_silent_min: int = 0  # …and when one is not heard for this many minutes (0: never)
    sos_alerts: bool = True  # a station sending a Mic-E EMERGENCY: a red bar until it is acknowledged
    answer_queries: bool = True  # answer ?APRS?, ?APRSP and the like (by radio only while transmitting)
    accept_incoming: bool = False
    files_accept: bool = False  # Files: other stations may connect and send us a file (YAPP); each is asked about
    # APRS-IS
    aprsis_enabled: bool = False
    licence_confirmed: bool = False
    aprsis_host: str = DEFAULT_APRSIS_HOST
    aprsis_port: int = DEFAULT_APRSIS_PORT
    aprsis_passcode: str = ""
    aprsis_radius_km: int = 50
    aprsis_filter: str = ""  # a whole APRS-IS filter typed in (e.g. "m/100 t/n"): instead of the radius
    aprsis_filters: str = ""  # the filter typed for each server: JSON {"host": "filter"}
    igate_rx: bool = False
    igate_tx: bool = False
    digi_mode: str = "off"  # APRS digipeater: "off", "fillin" (WIDE1-1) or "wide" (WIDEn-N up to digi_max_hops)
    digi_viscous: bool = True  # fill-in: wait 5 s and stay quiet when another digipeater repeats it first
    digi_max_hops: int = 2  # the most hops a WIDEn-N path may ask for to be repeated
    digi_aliases: str = ""  # also repeat frames addressed to these (e.g. RELAY), besides our callsign
    # station telemetry (digipeater and iGate numbers, aprs.fi graphs): "" off, "internet", "radio", "both"
    telemetry_via: str = ""
    telemetry_minutes: int = 20
    # App
    language: str = ""  # "", "cs" or "en"; empty = from the system
    show_internet: bool = True  # map and station list also show stations seen only on APRS-IS
    monitor_internet: bool = True  # the frame monitor also shows APRS-IS lines ([IS])
    monitor_dedupe: bool = False  # the frame monitor leaves out copies of a UI frame heard again within 30 s
    monitor_quiet: bool = False  # the frame monitor leaves out the nodes' NODES, BEACON and ID broadcasts
    monitor_hide_s: bool = False  # the frame monitor leaves out RR, RNR and REJ (a connected link's acknowledgements)
    terminal_log: bool = False  # each terminal connection's text also goes to a file (logs/DATE_CALL.txt)
    terminal_texts: str = "73 de {me}"  # the terminal's quick texts, one per line ({me}, {remote} filled in)
    msg_templates: str = ""  # message templates for every text field, one per line (empty: the defaults; templates.py)
    map_muted: bool = False  # map tiles faded, so the station labels stand out
    map_tag_colors: bool = True  # tags coloured by how a station was heard (ours red, tracked blue); off: all white
    map_aprs_symbols: bool = True  # the map's station icons from the aprs.fi set; off: the old emoji
    map_tag_fields: str = "weather"  # under the callsign on the map: speed, altitude, weather, age (maptags)
    map_course_arrow: bool = False  # an arrow at a moving station's symbol, the way it goes
    map_locators: bool = False  # the Maidenhead locator grid on the map (fields, squares, subsquares by the zoom)
    nav_target: str = ""  # navigation in the app: JSON {"kind": "place"|"station"|"route"|"trail", …} (nav_ui)
    nav_fit: bool = False  # navigating: the map keeps both us and the goal in view (zooms as they come closer)
    map_smooth: bool = True  # a phone, following us: the map slides evenly under us (more battery), else in steps
    map_speed_zoom: bool = False  # following us (the tracker on): the zoom goes by our speed (speedzoom.py)
    map_zoom_after: str = "speed"  # …zoomed by hand meanwhile: once back at us "speed" the zoom by speed again,
    # "offset" that much closer or further than it, "keep" the zoom set by hand
    map_view: str = ""  # where the map looked when last moved, "lat,lon,zoom": it opens there (not with the tracker on)
    map_heading_up: bool = False  # following us (the tracker on): the map turns so that where we go is up
    # APRS OTA: until this time (epoch, 0 = off) ask who is on the air every 30 minutes (over the internet) and
    # notify of new ops; switched on for 12 hours at most, so the bot is never asked for days on end
    ota_watch_until: float = 0.0
    trail_colors: str = ""  # a trail colour chosen per station, "OK1ABC-9=#1E88E5,..." (else each its own, trails.py)
    trail_calls: str = ""  # tracked stations, "OK1ABC-9,...": their trails drawn even with the trails off
    # tactical callsigns themselves are in the state (tactical.py), not here
    tactical_only: bool = False  # the map and the station list show only stations with a tactical (the filter)
    tactical_receive: bool = True  # apply tactical callsigns others send in messages to TACTICAL (as Xastir)
    map_trails: bool = False  # the map draws where each moving station went, in the last map_trail_min minutes
    map_trail_min: int = 30  # how far back the trails go: 15 min … 24 h (the map's trails button)
    map_files: str = ""  # imported offline maps (MBTiles, PMTiles, …), one path per line
    map_list: str = ""  # the imported maps hidden, renamed or put in another order in Settings (JSON, maplist.MapList)
    map_imported: bool = True  # offline: the imported map (when there is one) over the bundled one
    map_auto_order: bool = True  # imported maps: the most detailed on top; off: the order of the list (first on top)
    map_dos_retro: bool = False  # imported APRSdos maps drawn as APRSdos did: on black, nothing else under them
    spot_last: str = ""  # Messages › Spot: the last spot (JSON: program, reference, frequency, mode, gateway)
    map_rf_km: int = 0  # the map shows stations heard on the radio this far (0 = no limit)
    units_distance: str = ""  # "km", "mi"; "" = as the phone / computer is set (miles in the US and the UK)
    units_temperature: str = ""  # "C", "F"; "" = as the phone / computer is set (Fahrenheit in the US)
    units_pressure: str = ""  # "hPa", "inHg"; "" = as the phone / computer is set (inHg in the US)
    date_format: str = ""  # "dmy" 28.11.2026, "dmy_slash" 28/11/2026, "mdy" 11/28/2026, "iso"; "" = as the system
    clock_format: str = ""  # "24" or "12" (2:30 PM); "" = as the system (12 hours in the US)
    mic_e: bool = False  # our position as Mic-E (shorter on air, with a status)
    compressed: bool = False  # our position compressed (APRS 1.01 ch. 9: shorter, ~1 m exact); Mic-E wins
    mic_e_status: str = "en_route"  # the Mic-E status: off_duty … priority, "emergency" (always sent as Mic-E)
    position_ambiguity: int = 0  # privacy: our position less exact (0 exact; 1 ≈ 200 m, 2 ≈ 2 km, 3 ≈ 20 km, 4 ≈ 110 km)
    send_motion: bool = True  # privacy: speed and course go out with the position
    send_altitude: bool = True  # privacy: the altitude goes out with the position
    bulletin_km: int = 100  # the Bulletins screen: bulletins from stations this far (0 = all); heard by radio always
    # APRS OTA log to online logbooks: the QRZ logbook's access key; the eQSL.cc login (user empty: the callsign)
    qrz_key: str = ""
    eqsl_user: str = ""
    eqsl_password: str = ""
    eqsl_nickname: str = ""  # eQSL's "QTH Nickname", when the account has more than one
    # message history from aprs.fi: the user's own API key; the callsigns of the other devices (SSIDs of ours)
    aprsfi_key: str = ""
    aprsfi_calls: str = ""
    winlink_password: str = ""  # Winlink (APRSLink, WLNK-1): only characters of it go on air, never the password
    aircraft_sort: str = "time"  # the Aircraft list (More): "time", "distance", "call" (flight or registration)
    monitor_adsb: bool = True  # the frame monitor also shows the ADS-B aircraft ([ADS-B]) while a source is chosen
    stations_sort: str = "time"  # the Stations list: "time" (last heard first), "distance" (nearest first), "call"
    map_rf_direct: bool = False  # map: green lines to the stations heard straight (no digipeater)
    map_digi_cover: bool = False  # map: each digipeater's reach, lines to the stations it repeated first
    map_packet_ways: bool = False  # map: a packet heard through digipeaters draws its way for a few seconds
    map_spread: bool = True  # zoomed in (500 m): markers that would cover each other spread out, a grey line to the place
    map_ambiguity: bool = True  # a circle round a position sent less exact on purpose (APRS12c ch. 6)
    map_wx_shapes: bool = True  # weather warnings' areas (multiline objects) drawn on the map
    nws_alerts: bool = True  # the US weather service's alerts (NWS-WARN …): judged and drawn by their areas
    alert_opacity: int = 15  # how strongly warning areas are filled on the map (per cent, 0–60)
    map_count: bool = True  # under the map's buttons: how many stations are on the map
    map_weather: bool = True  # the map's corner shows the temperature from the weather stations around us
    map_radar: bool = False  # weather radar over the online map (NEXRAD in the US, LibreWXR elsewhere)
    radar_opacity: int = 35  # how strongly the radar covers the map (per cent, 10–90): the roads still show
    map_max_age_min: int = 120  # the map and the station list show stations heard in the last … minutes (0 = all)
    map_ghost_min: int = 0  # a station not heard for … minutes is drawn faded on the map (0 = never)
    map_objects: bool = True  # APRS objects on the map (the filter's "Show objects"); off hides them all
    hide_unverified: bool = False  # stations with no passcode (mostly CWOP weather) off the map and the list
    map_filters: str = ""  # before 2.5: the map showed only these kinds ("weather,road"); read once into hidden_types
    # the filter shared by the map and the station list (mapfilter.py): what is hidden; empty = everything shown
    hidden_types: str = ""  # "weather,digi,other"…
    hidden_sources: str = ""  # "igate,tak_net"… (stations from the internet: show_internet)
    map_tools_hidden: bool = False  # the map's button bar folded into one gear button
    map_online: str = "osm"  # the online map: "osm" (OpenStreetMap) or "otm" (OpenTopoMap: contours, hill shading)
    map_offline: bool = False  # the bundled offline map (borders, cities) instead of OpenStreetMap tiles
    gps_source: str = "manual"  # "manual" (latitude/longitude above), "usb" (an NMEA GPS module), "phone", "gpsd"
    gps_type: str = ""  # the GPS for profiles that use one ("phone", "usb", "gpsd"); gps_source is what is in use
    gps_off: bool = False  # switched off in the top bar: a phone with no position typed in keeps it off after a restart
    gps_device: str = ""  # its serial port
    gps_baudrate: int = 0  # 0 = find it automatically
    gpsd_host: str = "localhost"  # gpsd: where it runs (usually this computer)
    gpsd_port: int = 2947
    tak_enabled: bool = False  # TAK mode: only TAK positions and GeoChat over the radio
    tak_callsign: str = ""  # TAK callsign shown to others; empty = the station callsign
    tak_team: str = "Cyan"
    tak_role: str = "Team Member"
    tak_uvcore: bool = True  # also in the UV-CORE plugin's packets (ATAK with a BTECH UV-PRO): heard, answered, sent
    tak_interval_min: int = 2  # own position every N minutes (0 = only when asked)
    # TAK on the network (ATAK / WinTAK / iTAK, takgate): APRS stations out as CoT, TAK users in to the map
    tak_net_out: bool = False  # send the heard APRS stations to TAK clients
    tak_net_rf_only: bool = False  # …only those heard by radio (not over the internet)
    tak_net_targets: str = ""  # "host:port …"; empty = ATAK on this phone (127.0.0.1:4242) / multicast on a computer
    tak_net_icons: bool = True  # name our icon set's pictures in the events; a TAK client without the set
    # installed draws its usual marker of the CoT type (ATAK's IconsMapAdapter falls back to it)
    tak_net_in: bool = False  # show TAK users heard on the network (multicast 239.2.3.1:6969) on the map
    # ADS-B aircraft on the map (aprs_kiss_core/adsb.py): shown only, never sent, never in the station list
    adsb_source: str = "off"  # "off", "local" (own receiver: readsb, dump1090…), or one of adsb.ONLINE
    adsb_receiver: str = ""  # the own receiver's address (host, host:port or the aircraft.json URL;
    # http://user:password@host/… for one behind a password, so a secret too: never shown or logged)
    adsb_radius_km: float = 100.0  # online sources: aircraft within this distance…
    adsb_near_me: bool = True  # …of where we are; False: of the map's middle, wherever it looks
    adsb_key: str = ""  # airplanes.live: the user's own API key (its X-API-Key header)
    adsb_adsbx_key: str = ""  # ADS-B Exchange: the user's own RapidAPI key (x-rapidapi-key)
    map_adsb: bool = True  # the map menu's "Aircraft (ADS-B)": drawn when a source is chosen
    adsb_tag_fields: str = adsb.DEFAULT_TAGS  # under each aircraft's name on the map (adsb.TAG_FIELDS)
    map_adsb_trails: bool = True  # the map menu's "Aircraft trails": each aircraft's last few minutes as a line
    vara_host: str = ""  # VARA FM's address for the terminal (empty = no VARA)
    vara_port: int = 8300  # its command port; the data port is the next one
    bbs_enabled: bool = False  # run the BBS server (its own SSID, below)
    bbs_ssid: int = 1  # the BBS answers on your callsign with this SSID
    bbs_list: str = ""  # saved BBSes and nodes for the terminal: JSON [{"call": ..., "path": ...}]
    check_updates: bool = True
    update_beta: bool = False  # also offer beta versions (pre-releases on GitHub): for testers  # ask GitHub once a day whether a newer version is out
    seen_version: str = ""  # the version whose changes were last shown (after an update: what is new)
    disclaimer_accepted: bool = False  # the first-start warning (transmitting needs a licence) was accepted
    language_asked: bool = False
    bbs_sentence_ok: bool = False  # the BBS SERVER sentence was typed once: not asked again
    tak_sentence_ok: bool = False  # the same for TAK  # the first start asked which language to use
    run_background: bool = False  # Android: keep running when not on screen (a notification shows it)
    rough_told: bool = False  # phones: said that only an approximate location is allowed (until it is precise again)
    location_told: bool = False  # Android: the user agreed to the location being used in the background too
    keep_screen_on: str = "never"  # "never", "tak" (while TAK runs), "power" (while plugged in) or "always": the screen does not go dark
    sound_tx: bool = False  # a short beep whenever the radio transmits
    sound_messages: bool = True  # a sound for a new APRS message
    sound_acked: bool = True  # … when our message is acknowledged
    msg_retries: str = "30, 60, 120, 240"  # seconds between a message's tries until it is acknowledged
    msg_retry_heard: bool = False  # after the last of them: once more whenever the station is heard
    msg_retry_heard_minutes: int = 120  # … for this long; 0: with no limit
    message_ascii: bool = False  # send messages without accents (radios that show only ASCII)
    # Message Groups (APRS 1.2 ch. 14): addressees read besides our own callsign; never acknowledged. None unless
    # chosen: over APRS-IS they come from the whole world
    message_groups: str = ""
    # what the packet chat shows: "standard" (CQ, QST, ALL and us), "all" plain text, "direct" (us only) or
    # "custom": what is sent to one of chat_rx_calls
    chat_rx: str = "standard"
    chat_rx_calls: str = ""
    # callsigns whose messages, packet chat, bulletins and offered files are not shown (every SSID of them)
    blocked_calls: str = ""
    groups_opt_in: bool = True  # saved from 2.10.1 on; missing = 2.10.0 saved its "ALL, QST, CQ" default (cleared)
    backup_auto: bool = False  # a computer: a backup of all the app's data once a day, into backup_folder
    backup_folder: str = ""  # empty: aprs-kiss-backups in the home folder
    backup_keep: int = 14  # the newest N daily backups stay (0 = all of them)
    thursday_via: str = ""
    ota_via: str = ""  # how commands to the APRS OTA bot go (HOST and QSL always by radio)
    # Winlink over the internet (telnet): its screen hidden until the Winlink servers accept our client type
    # (they turn unknown ones away; the test server cms-z.winlink.org takes them)
    winlink_telnet: bool = False
    winlink_host: str = ""  # "" = server.winlink.org
    # the objects' REST API for other programs (aprs_kiss_core/objects_api.py, docs/API.md)
    api_enabled: bool = False
    api_lan: bool = False  # also from other computers in the network (else this computer only)
    api_port: int = 8765
    api_key: str = ""  # Authorization: Bearer <key>
    chat_via: str = ""  # packet chat over these digipeaters ("N0CALL-1,N1CALL"); "": direct
    via_presets: str = "{}"  # JSON: name -> such a path
    mesnet_override: bool = False  # MesNet takes chat_via too, instead of the ways it has learnt
    mesnet_baud: int = 1200  # the TNC's speed for MesNet: 1200 (FM, VHF) or 300 (HF SSB); sets the retry times
    api_send: bool = False  # the API may also send messages and queries (POST /send), not only objects
    start_mode: str = "last"  # computers: what runs after the start (startmode.MODES); "last": as it was left
    tx_on_start: bool = False  # Transmit switched on by itself after every start (an unattended digipeater or iGate)
    object_via: str = ""  # how our APRS objects go (as message_via)
    bulletin_via: str = ""  # the same for our bulletins  # the same for APRS Thursday; "" = internet
    message_ids: bool = True  # False: messages without a number ({MM}): once, nobody acknowledges them
    message_via: str = ""  # how messages go: "radio", "internet", "both"; "" = by the APRS-IS switch (beacon_is)
    sound_chat: bool = True  # … for a new packet chat line
    sound_tak: bool = True  # … for a new TAK GeoChat message
    sound_road: bool = True  # … for a road incident ahead (tracker)
    sound_meet: bool = True  # … for a moving station ahead (tracker)
    last_heard_box: str = "off"  # the last station heard, in a box over the map: "off", "rf" (by radio), "all"
    menu_hidden: bool = False  # a computer: the menu hidden behind ☰, sliding in from the side as on a phone
    theme: str = "auto"  # auto (as the desktop), light, dark
    color_scheme: str = "sage"  # sage, slate, sand, classic (the app theme's colours)

    @property
    def configured(self) -> bool:
        return bool(self.callsign)

    @property
    def has_position(self) -> bool:
        return self.latitude is not None and self.longitude is not None

    @property
    def aprsis_on(self) -> bool:
        return self.aprsis_enabled and self.licence_confirmed

    def kiss_port_clash(self) -> bool:
        """The network KISS server on the port of the TNC this computer connects to (Direwolf's 8001, say)."""
        tnc_port = int(self.direwolf_port if self.connection == "direwolf" else self.port or 0)
        local = self.connection == "direwolf" or str(self.host).strip().lower() in (
            "127.0.0.1", "localhost", "::1", "0.0.0.0")  # noqa: S104
        return self.kiss_server != "off" and self.connection in ("tcp", "direwolf") and local \
            and tnc_port == int(self.kiss_server_port)

    def tnc_init_commands(self) -> tuple[str, ...]:
        """The serial TNC's commands into KISS, as typed: one per line or ";" between them."""
        return tuple(c.strip() for c in (self.tnc_init or "").replace(";", "\n").splitlines() if c.strip())

    @staticmethod
    def via_path(value: str) -> list[Address]:
        """The digipeaters of "N0CALL-1,N1CALL"; ValueError when it is not such a path."""
        hops = value.split(",") if value.strip() else []
        if len(hops) > 8:
            raise ValueError("Maximum 8 digipeaters")
        path = []
        for hop in hops:
            call = hop.strip()
            if not re.fullmatch(r"[A-Za-z0-9]{1,6}(?:-[0-9]{1,2})?", call):
                raise ValueError(f"Invalid digipeater: {call!r}")
            path.append(Address.parse(call))
        return path

    def paths(self) -> list[str]:
        return [p.strip().upper() for p in (self.path or "").replace(" ", ",").split(",") if p.strip()]

    def validate(self) -> Config:
        """Normalise and check; raises ValueError with a short reason."""
        if not 1 <= int(self.api_port or 0) <= 65535:
            self.api_port = 8765
        self.backup_keep = max(0, int(self.backup_keep or 0))
        try:
            self.msg_retry_heard_minutes = max(0, min(1440, int(self.msg_retry_heard_minutes)))
        except (TypeError, ValueError):
            self.msg_retry_heard_minutes = 120
        self.message_groups = ", ".join(self.groups())
        self.blocked_calls = ", ".join(self.blocked())
        if self.mic_e_status == "emergency" and is_placeholder_call(self.callsign):
            self.mic_e_status = "en_route"  # an EMERGENCY needs a real callsign: help must know who calls
        self.aprsis_filter = " ".join(str(self.aprsis_filter or "").split())[:512]  # one line, single spaces
        if self.last_heard_box not in ("off", "rf", "all"):
            self.last_heard_box = "off"
        for name, top in (("txdelay_ms", 2550), ("kiss_persistence", 255), ("kiss_slottime_ms", 2550),
                          ("ax25_t2_ms", 10000)):
            try:
                setattr(self, name, max(0, min(top, int(getattr(self, name) or 0))))
            except (TypeError, ValueError):
                setattr(self, name, 0)
        if self.map_zoom_after not in ("speed", "offset", "keep"):
            self.map_zoom_after = "speed"
        if self.kiss_server not in ("off", "rx", "full"):
            self.kiss_server = "off"
        try:
            self.kiss_server_port = int(self.kiss_server_port)
        except (TypeError, ValueError):
            self.kiss_server_port = 8001
        if not 1 <= self.kiss_server_port <= 65535:
            self.kiss_server_port = 8001
        if self.start_mode not in ("last", "tracker", "digi", "igate", "digigate", "bbs"):
            self.start_mode = "last"
        self.backup_folder = str(self.backup_folder or "").strip()
        for name in ("qrz_key", "eqsl_user", "eqsl_password", "eqsl_nickname"):
            setattr(self, name, str(getattr(self, name) or "").strip())
        self.aprsfi_key = str(self.aprsfi_key or "").strip()
        self.aprsfi_calls = " ".join(str(self.aprsfi_calls or "").upper().replace(",", " ").split())[:200]
        if self.callsign:
            self.callsign = str(Address.parse(self.callsign.strip()))
        for p in self.paths():
            Address.parse(p)
        self.path = ",".join(self.paths())
        if len(self.symbol) != 2:
            raise ValueError("The symbol is two characters: table and code")
        if self.aprsis_passcode and not str(self.aprsis_passcode).lstrip("-").isdigit():
            raise ValueError("The passcode is a number")
        for name in ("latitude", "longitude"):
            value = getattr(self, name)
            if value in ("", None):
                setattr(self, name, None)
                continue
            value = float(value)
            if not math.isfinite(value) or abs(value) > (90 if name == "latitude" else 180):
                raise ValueError(f"Invalid {name}")
            setattr(self, name, value)
        if self.beacon_minutes and self.beacon_minutes < MIN_BEACON_MINUTES:
            self.beacon_minutes = MIN_BEACON_MINUTES
        if self.tracker_mode not in ("fixed", "smart"):
            self.tracker_mode = "fixed"
        self.map_filters = mapfilter.join(mapfilter.parse(self.map_filters))
        self.hidden_types = mapfilter.join_types(mapfilter.parse_types(self.hidden_types))
        self.hidden_sources = mapfilter.join_sources(mapfilter.parse_sources(self.hidden_sources))
        self.map_rf_km = max(0, int(self.map_rf_km or 0))
        if self.map_online not in ("osm", "otm"):
            self.map_online = "osm"
        if self.mic_e_status not in aprs.MIC_E_STATUS:
            self.mic_e_status = "en_route"
        self.position_ambiguity = min(4, max(0, int(self.position_ambiguity or 0)))
        self.bulletin_km = max(0, int(self.bulletin_km or 0))
        self.alert_opacity = min(60, max(0, int(self.alert_opacity if self.alert_opacity is not None else 15)))
        self.radar_opacity = min(90, max(10, int(self.radar_opacity if self.radar_opacity is not None else 35)))
        if self.adsb_source not in adsb.SOURCES:
            self.adsb_source = "off"
        self.adsb_radius_km = min(460.0, max(float(adsb.MIN_RADIUS_KM), float(self.adsb_radius_km or 100)))
        self.adsb_receiver = (self.adsb_receiver or "").strip()
        self.adsb_key = str(self.adsb_key or "").strip()
        self.adsb_adsbx_key = str(self.adsb_adsbx_key or "").strip()
        self.adsb_tag_fields = adsb.tag_joined(adsb.tag_fields(self.adsb_tag_fields))
        if self.telemetry_via not in ("", "internet", "radio", "both"):
            self.telemetry_via = ""
        minutes = int(self.telemetry_minutes or 20)
        self.telemetry_minutes = minutes if minutes in (10, 20, 30, 60) else 20
        if self.aircraft_sort not in ("time", "distance", "call"):
            self.aircraft_sort = "time"
        if self.stations_sort not in ("time", "distance", "call"):
            self.stations_sort = "time"
        if self.units_distance not in ("", "km", "mi"):
            self.units_distance = ""
        if self.units_temperature not in ("", "C", "F"):
            self.units_temperature = ""
        if self.units_pressure not in ("", "hPa", "inHg"):
            self.units_pressure = ""
        if self.date_format not in ("", "dmy", "dmy_slash", "mdy", "iso"):
            self.date_format = ""
        if self.clock_format not in ("", "12", "24"):
            self.clock_format = ""
        if self.gps_type not in profiles.GPS_TYPES:
            self.gps_type = self.gps_source if self.gps_source in profiles.GPS_TYPES else ""
        types = tracker.load_types(self.tracker_types)
        self.tracker_types = tracker.dump_types(types)
        profiles.normalize(self)
        if self.tracker_profile not in types:
            self.tracker_profile = "car"
        self.tracker_minutes = min(60, max(1, int(self.tracker_minutes or 2)))
        self.tracker_still_minutes = min(120, max(5, int(self.tracker_still_minutes or 60)))
        if self.road_alert_km not in roadalert.DISTANCES_KM:
            self.road_alert_km = 5
        if self.watch_near_km not in watch.NEAR_KM:
            self.watch_near_km = 0
        if self.watch_silent_min not in watch.SILENT_MINUTES:
            self.watch_silent_min = 0
        if self.gps_source not in ("manual", "usb", "phone", "gpsd"):
            self.gps_source = "manual"
        self.gps_off = bool(self.gps_off) and self.gps_source == "manual"  # a GPS chosen since: not off
        self.gpsd_host = str(self.gpsd_host or "").strip() or "localhost"
        self.gpsd_port = int(self.gpsd_port or 2947)
        if not 0 < self.gpsd_port < 65536:
            raise ValueError("Invalid gpsd port")
        self.direwolf_port = int(self.direwolf_port or 8101)
        if not 0 < self.direwolf_port < 65536:
            raise ValueError("Port out of range")
        if self.connection == "tcp" and not (0 < int(self.port) < 65536):
            raise ValueError("Invalid TCP port")
        return self  # licence_confirmed stays when APRS-IS is switched off: the sentence is typed once

    @property
    def map_paths(self) -> list[str]:
        return [line for line in self.map_files.splitlines() if line.strip()]

    @staticmethod
    def chat_destinations(value: str) -> str:
        """The list of destinations put in order; ValueError when one is not a callsign (or is an APRS one)."""
        items = [s.strip() for s in value.split(",") if s.strip()]
        for item in items:
            if item.upper().startswith("AP") or not re.fullmatch(r"[A-Za-z0-9]{1,6}(?:-[0-9]{1,2})?", item):
                raise ValueError(item)
        return ",".join(dict.fromkeys(str(Address.parse(s)) for s in items))

    def groups(self) -> list[str]:
        """The message groups read (APRS 1.2 ch. 14, Message Groups): names of up to 9 letters, digits or "-",
        in capitals, each once. Bulletins (BLN…) and weather alerts (NWS…) have their own board, and our own
        callsign is ours anyway: left out."""
        out: list[str] = []
        for word in str(self.message_groups or "").replace(";", ",").replace(",", " ").split():
            word = word.strip().upper()
            if (re.fullmatch(r"[A-Z0-9-]{1,9}", word) and not word.startswith(("BLN", "NWS"))
                    and word != str(self.callsign or "").strip().upper() and word not in out):
                out.append(word)
        return out

    def blocked(self) -> list[str]:
        """The blocked callsigns without their SSIDs, in capitals, each once; our own is never one of them."""
        mine = str(self.callsign or "").strip().upper().split("-")[0]
        out: list[str] = []
        for word in str(self.blocked_calls or "").replace(";", ",").replace(",", " ").split():
            base = word.strip().upper().split("-")[0]
            if base and base != mine and base not in out:
                out.append(base)
        return out

    def is_blocked(self, call: str | None) -> bool:
        """The station, with any SSID, was blocked by the user."""
        return bool(self.blocked_calls) and str(call or "").strip().upper().split("-")[0] in self.blocked()

    def set_blocked(self, call: str, on: bool) -> None:
        base = str(call or "").strip().upper().split("-")[0]
        self.blocked_calls = ", ".join([c for c in self.blocked() if c != base] + ([base] if on else []))
        self.blocked_calls = ", ".join(self.blocked())  # as kept: never our own

    def retry_delays(self) -> tuple[int, ...]:
        """The message retry schedule: 1–10 waits of 10 s to 1 h (anything else falls back to the default)."""
        try:
            out = tuple(int(x) for x in str(self.msg_retries).replace(";", ",").split(",") if x.strip())
        except ValueError:
            out = ()
        if not out or len(out) > 10 or any(not 10 <= x <= 3600 for x in out):
            return (30, 60, 120, 240)
        return out

    def is_filter_for(self, host: str) -> str:
        """The APRS-IS filter typed for this server (each server remembers its own)."""
        try:
            items = json.loads(self.aprsis_filters) if self.aprsis_filters else {}
        except ValueError:
            items = {}
        return str(items.get((host or "").strip().lower(), "")) if isinstance(items, dict) else ""

    def keep_is_filter(self) -> None:
        """The current filter remembered for the current server."""
        try:
            items = json.loads(self.aprsis_filters) if self.aprsis_filters else {}
        except ValueError:
            items = {}
        if not isinstance(items, dict):
            items = {}
        host = (self.aprsis_host or "").strip().lower()
        if self.aprsis_filter:
            items[host] = self.aprsis_filter
        else:
            items.pop(host, None)
        self.aprsis_filters = json.dumps(items, ensure_ascii=False) if items else ""

    def saved_bbs(self) -> list[dict[str, str]]:
        """The terminal's saved stations, each {"call", "path"}, in the order they were saved."""
        try:
            items = json.loads(self.bbs_list) if self.bbs_list else []
        except ValueError:
            return []
        out = []
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict) and str(item.get("call", "")).strip():
                out.append({"call": str(item["call"]).strip().upper(), "path": str(item.get("path", "")).strip().upper()})
        return out

    def save_bbs(self, call: str, path: str = "") -> None:
        """Add a station, or update its path when it is already saved."""
        call, path = call.strip().upper(), path.strip().upper()
        items = [i for i in self.saved_bbs() if i["call"] != call]
        items.append({"call": call, "path": path})
        self.bbs_list = json.dumps(items)

    def remove_bbs(self, call: str) -> None:
        self.bbs_list = json.dumps([i for i in self.saved_bbs() if i["call"] != call.strip().upper()])

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Config:
        """Unknown keys are ignored, values are coerced to the field's type."""
        out = cls()
        for f in fields(cls):
            if f.name not in data:
                continue
            value = data[f.name]
            default = getattr(out, f.name)
            try:
                if value is None or value == "":
                    value = None if f.name in ("latitude", "longitude") else ("" if isinstance(default, str) else default)
                elif isinstance(default, bool):
                    value = value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes", "on")
                elif isinstance(default, int):
                    value = int(value)
                elif isinstance(default, float) or f.name in ("latitude", "longitude"):
                    value = float(value)  # a float came back from JSON as a string would compare as text
                else:
                    value = str(value)
            except (TypeError, ValueError):
                value = default
            setattr(out, f.name, value)
        if out.mesnet_override:
            try:
                out.mesnet_override = bool(out.via_path(out.chat_via))
            except ValueError:
                out.mesnet_override = False
        if out.map_filters and "hidden_types" not in data:
            # saved before the shared filter: "show only these kinds" becomes "hide the other types"
            out.hidden_types = mapfilter.join_types(mapfilter.from_kinds(mapfilter.parse(out.map_filters)))
        out.map_filters = ""
        try:
            out.chat_rx_calls = cls.chat_destinations(out.chat_rx_calls)
        except ValueError:
            out.chat_rx_calls = ""
        if out.chat_rx not in ("standard", "all", "direct", "custom") or (out.chat_rx == "custom" and not out.chat_rx_calls):
            out.chat_rx = "standard"
        if "trail_calls" not in data and out.trail_colors:
            # before the Track box a chosen colour also kept the station's trail on the map: tracked now
            out.trail_calls = ",".join(sorted(trails.parse_colors(out.trail_colors)))
        if "groups_opt_in" not in data and out.groups() == ["ALL", "QST", "CQ"]:
            # 2.10.0 read ALL, QST and CQ by default (and saved them): off now, as for a new install
            out.message_groups = ""
        return out


def data_dir() -> Path:
    """A writable folder for settings and history.

    Apps built with `flet build` (also on Android/iOS) get FLET_APP_STORAGE_DATA;
    otherwise the usual per-user folder (~/.local/share/aprs-kiss on Linux,
    %LOCALAPPDATA%\\aprs-kiss on Windows). APRS_KISS_DATA overrides both.
    """
    for var in ("APRS_KISS_DATA", "FLET_APP_STORAGE_DATA"):
        if os.environ.get(var):
            path = Path(os.environ[var])
            break
    else:
        from platformdirs import user_data_dir  # noqa: PLC0415

        path = Path(user_data_dir(APP_NAME, appauthor=False))
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as err:
        _LOGGER.warning("Could not read %s: %s", path, err)
        return None


def load_config(folder: Path | None = None) -> Config:
    data = _read_json((folder or data_dir()) / "config.json")
    return Config.from_dict(data) if isinstance(data, dict) else Config()


PLACEHOLDER_CALLS = ("N0CALL", "NOCALL", "MYCALL", "N0CALL-0")


def is_placeholder_call(call: str) -> bool:
    """No real callsign: empty or one of the examples (N0CALL…): never an EMERGENCY from it."""
    return (call or "").strip().upper().split("-")[0] in ("",) + PLACEHOLDER_CALLS


# values a start mode from the command line switched for this run only: {key: (saved before, switched to)}.
# They are saved as they were, unless changed again meanwhile.
SESSION_ONLY: dict[str, tuple[Any, Any]] = {}


def save_config(config: Config, folder: Path | None = None) -> None:
    data = config.to_dict()
    for key, (before, now) in SESSION_ONLY.items():
        if data.get(key) == now:
            data[key] = before
    _write_json((folder or data_dir()) / "config.json", data)


def load_state(folder: Path | None = None) -> dict[str, Any]:
    data = _read_json((folder or data_dir()) / "state.json")
    return data if isinstance(data, dict) else {}


def save_state(state: dict[str, Any], folder: Path | None = None) -> None:
    _write_json((folder or data_dir()) / "state.json", state)


def load_heard(folder: Path | None = None) -> list[dict[str, Any]]:
    """The stations heard before the last stop (heard.json; apart from state.json, being saved often)."""
    data = _read_json((folder or data_dir()) / "heard.json")
    return [e for e in data if isinstance(e, dict) and e.get("call")] if isinstance(data, list) else []


def save_heard(entries: list[dict[str, Any]], folder: Path | None = None) -> None:
    try:
        _write_json((folder or data_dir()) / "heard.json", entries)
    except (OSError, TypeError, ValueError) as err:  # a value JSON cannot hold must not stop the app
        _LOGGER.warning("Could not save the stations heard: %s", err)
