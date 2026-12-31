# Changelog

From 2.17.4 on the integration has the same version as the [APRS & Packet app](https://github.com/michalsiman/aprs-kiss-app)
whose core it carries, so numbers may be skipped here. 0.30.3 was the last one of its own.

## [2.18.4] - 2026-12-31

Pre-release: core synced with the app's 2.18.4 beta. Its fixes are in the app's own screens; nothing changes in Home Assistant.

## [2.18.3] - 2026-12-31

Pre-release: core synced with the app's 2.18.3 beta. New in Home Assistant:

- **Messages to one station go one at a time**: while an earlier one waits for its acknowledgement, the next one waits for its turn (up to 11½ minutes with the default retries). Messages to other stations do not wait.
- **A message that cannot go out waits** (transmitting off, nothing connected) and goes once it can, instead of using up its tries.
- **Three more APRS queries are answered** when answering is on: ?APRSO, ?APRSM and ?APRSH.
- Positions rounded off in the latitude only are read.

## [2.18.2] - 2026-12-30

Pre-release: core synced with the app's 2.18.2 beta: no freeze over a full map and aircraft only in a circle around you, both in the app only; nothing changes in Home Assistant.

## [2.18.1] - 2026-12-30

Pre-release: core synced with the app's 2.18.1 beta: zoom of the map by speed and smooth movement of the map while the tracker runs, used by the app only; nothing changes in Home Assistant.

## [2.18.0] - 2026-12-29

Core synced with the app's stable 2.18.0, with the pre-releases 0.30.1 – 0.30.3, 2.17.4 and 2.17.5 below. New since 0.30.0 in Home Assistant: a connection to APRS-IS that dies unnoticed is noticed after a minute instead of four and the last position is sent once more; with the iGate passing messages to the radio, only stations heard by radio themselves count as local. The version is now the app's. The entities do not change.

## [2.17.5] - 2026-12-29

Pre-release: core synced with the app's 2.17.5 beta: a warning in the app when the phone gives only an approximate location; nothing changes in Home Assistant.

## [2.17.4] - 2026-12-29

Pre-release: core synced with the app's 2.17.4 beta, and the version is now the app's (0.30.3 → 2.17.4). With the iGate passing messages from the internet to the radio, only stations heard by radio themselves count as local, not those relayed by another iGate. The entities do not change.

## [0.30.3] - 2026-12-29

Pre-release: core synced with the app's 2.17.3 beta. With APRS-IS switched on, a connection that dies unnoticed is noticed after a minute instead of four, and the last position is sent once more if nothing shows that it got through. The entities do not change.

## [0.30.2] - 2026-12-28

Pre-release: core synced with the app's 2.17.2 beta: measuring with two fingers on the app's map; nothing changes in Home Assistant.

## [0.30.1] - 2026-12-28

Pre-release: core synced with the app's 2.17.1 beta: a gap between the lists in the app's Settings; nothing changes in Home Assistant.

## [0.30.0] - 2026-12-28

Core synced with the app's stable 2.17.0, with the pre-releases 0.29.1 – 0.29.3 below: the packet chat over digipeaters, street maps from Navit's map files and blocked stations are used by the app only; Home Assistant's entities do not change.

## [0.29.3] - 2026-12-28

Pre-release: core synced with the app's 2.16.3 beta: a Bluetooth LE serial link that may be no TNC is told apart – used by the app only; nothing changes in Home Assistant.

## [0.29.2] - 2026-12-28

Pre-release: core synced with the app's 2.16.2 beta: the packet chat over digipeaters, the choice of what it shows and street maps drawn from Navit's map files (with the DejaVu Sans font, 0.7 MB) – used by the app only. In Home Assistant the chat works as before, a Navit map (.bin) cannot be uploaded, and the entities do not change.

## [0.29.1] - 2026-12-27

Pre-release: core synced with the app's 2.16.1 beta: blocked stations, a calmer detection of driving, the position in station profiles set apart for the tracker off and on – used by the app; Home Assistant's entities do not change.

## [0.29.0] - 2026-12-26

Core synced with the app's stable 2.16.0: ADS-B aircraft (with a copy of the FAA's registry, 1.2 MB), tactical callsigns, SmartBeaconing travel types of your own and the offline maps list – used by the app; ADS-B stays off and Home Assistant's entities do not change.

## [0.28.0] - 2026-12-21

Core synced with the app's stable 2.15.0: a connected session no longer sends a second acknowledgement after answering a peer's poll – used by the app; Home Assistant's entities do not change.

## [0.27.0] - 2026-12-19

Core synced with the app's stable 2.14.0: area objects (circles, boxes, lines…) read and drawn, symbol overlays, sturdier serial TNC links, a connected session that no longer answers into a peer's burst of frames, and the TNC's persistence and slot time – used by the app; Home Assistant's entities do not change.

## [0.26.0] - 2026-12-15

Stable version with the pre-releases 0.25.1 – 0.25.3, core synced with the app's stable 2.13.0: station profiles, trail colours and gpsd, routes shown and followed one by one, the Monitor's search with field filters and the unverified (CWOP) stations recognised – all used by the app; Home Assistant keeps one station and nothing changes in its entities.

## [0.25.3] - 2026-12-14

Pre-release: core synced with the app's 2.12.3 beta (its version number only; the new order of the app's Settings
does not touch Home Assistant). Nothing changes in Home Assistant's entities.

## [0.25.2] - 2026-12-13

Pre-release: core synced with the app's 2.12.2 beta – station profiles with names, shared SSIDs and settings of
their own (Home Assistant keeps one station and does not use profiles), and erasing everything to start over
(only in the app). Nothing changes in Home Assistant's entities.

## [0.25.1] - 2026-12-13

Pre-release: core synced with the app's 2.12.1 beta – trail colours chosen from the callsign and the stations whose
trail is tracked, and a position from gpsd (both used by the app; nothing changes in Home Assistant's entities).

## [0.25.0] - 2026-12-12

Stable version with the pre-releases 0.24.1 – 0.24.10, core synced with the app's stable 2.12.0: a compressed
position and messages without numbers, services in groups, NWS weather alerts read whole, the app's network KISS TNC
server in the core (Home Assistant does not start it), and the API telling the app's mode.

## [0.24.10] - 2026-12-12

Pre-release: core synced with the app's 2.11.10 beta – the NWS weather alert area lists are read whole (numbers
without leading zeros, lists going on into another state) and SKY statements are recognised.

## [0.24.9] - 2026-12-12

Pre-release: core synced with the app's 2.11.9 beta (the core gains the app's network KISS TNC server; Home Assistant
does not start it). Nothing changes in Home Assistant's entities.

## [0.24.8] - 2026-12-12

Pre-release: core synced with the app's 2.11.8 beta (the app's own update on a Raspberry Pi station server lives in
the app, not in the core). Nothing changes in Home Assistant's entities.

## [0.24.7] - 2026-12-12

Pre-release: core synced with the app's 2.11.7 beta – the core can send a compressed position and messages without
numbers (both chosen in the app's settings; off by default). Nothing changes in Home Assistant's entities.

## [0.24.6] - 2026-12-12

Pre-release: core synced with the app's 2.11.6 beta (the app's list of APRS services, now in groups with every
command's arguments). Nothing changes in Home Assistant's entities.

## [0.24.5] - 2026-12-11

Pre-release: core synced with the app's 2.11.5 beta – ?APRSV answered with the version, ?WX? answered when an
object carries a WXNOW.TXT weather file. Nothing changes in Home Assistant's entities.

## [0.24.4] - 2026-12-11

Pre-release: core synced with the app's 2.11.4 beta (the app's last heard box: which packets count and the way
they came). Nothing changes in Home Assistant's entities.

## [0.24.3] - 2026-12-11

Pre-release: core synced with the app's 2.11.3 beta – Mic-E comments without the radio's own marks (`>testing^`
from a TH-D74 is now `testing`). Nothing changes in Home Assistant's entities.

## [0.24.2] - 2026-12-10

Pre-release: core synced with the app's 2.11.2 beta (only its version; the changes are in the app's screens).
Nothing changes in Home Assistant's entities.

## [0.24.1] - 2026-12-10

Pre-release: core synced with the app's 2.11.1 beta – full trails for trackers heard over APRS-IS, no message
groups in the automatic APRS-IS filter, weather objects from others show their wind (and objects can carry a
WXNOW.TXT weather file). Nothing changes in Home Assistant's entities.

## [0.24.0] - 2026-12-10

Stable version: core synced with the app's 2.11.0 (message groups off by default). Nothing changes in Home
Assistant's entities.

## [0.23.1] - 2026-12-10

Pre-release: core synced with the app's 2.10.1 beta (message groups off by default; a radar strength setting the
integration does not use). Nothing changes in Home Assistant's entities.

## [0.23.0] - 2026-12-10

Stable version: core synced with the app's 2.10.0 (EMERGENCY tracking and silent-station checks, message
groups, the new message number format, queries per APRS 1.2, dead reckoning). Message groups stay off in Home
Assistant; nothing changes in its entities.

## [0.22.0] - 2026-12-09

Stable version: core synced with the app's 2.9.0 (the Raspberry Pi's USB TNC recovery lives in the core but
works only on a Pi running the app itself). Nothing changes in Home Assistant's entities.

## [0.21.0] - 2026-12-09

Stable version: core synced with the app's 2.8.0 (a USB TNC is found again in another socket; the Raspberry Pi
5's debug connector is not taken for a TNC). Nothing changes in Home Assistant's entities.

## [0.20.0] - 2026-12-09

Stable version: core synced with the app's 2.7.0 (with 0.19.1–0.19.2: a web address without https:// is
recognised as a link; the app's REST API tells the station's counters). Nothing changes in Home Assistant's
entities.

## [0.19.2] - 2026-12-09 (beta)

Core synced with the app's 2.6.2 beta (the app's REST API tells the station's counters). Nothing changes in Home
Assistant's entities.

## [0.19.1] - 2026-12-09 (beta)

Core synced with the app's 2.6.1 beta (a web address without https:// is recognised as a link). Nothing changes
in Home Assistant's entities.

## [0.19.0] - 2026-12-08

Stable version: core synced with the app's 2.6.0 (with 0.18.1–0.18.3: the aprs.fi message history, US weather
service alerts by their areas, APRS On The Air planned ops). Nothing changes in Home Assistant's entities.

## [0.18.3] - 2026-12-08 (beta)

Core synced with the app's 2.5.3 beta (APRS On The Air: planned ops the bot took). Nothing changes in
Home Assistant's entities.

## [0.18.2] - 2026-12-07 (beta)

Core synced with the app's 2.5.2 beta (US weather service alerts judged by their counties and zones, asked for
only in or near the US). Nothing changes in Home Assistant's entities.

## [0.18.1] - 2026-12-07 (beta)

Core synced with the app's 2.5.1 beta (the aprs.fi message history in the core). Nothing changes in Home
Assistant's entities.

## [0.18.0] - 2026-12-06

Stable version: core synced with the app's 2.5.0 (with 0.17.1–0.17.2: MesNet on Python 3.10, the station filter's
rules). Nothing changes in Home Assistant's entities.

## [0.17.2] - 2026-12-06 (beta)

Core synced with the app's 2.4.2 beta (the station filter's rules: sources and types; an old map filter setting
is converted). Nothing changes in Home Assistant's entities.

## [0.17.1] - 2026-12-06 (beta)

Core synced with the app's 2.4.1 beta (MesNet: longer messages fixed on Python 3.10). Nothing changes in Home
Assistant's entities.

## [0.17.0] - 2026-12-06

Stable version: core synced with the app's 2.4.0 (the MesNet core follows the official MesNet protocol
specification 1.0). Nothing changes in Home Assistant's entities.

## [0.16.0] - 2026-12-06

Stable version: core synced with the app's 2.3.0 (with 0.15.1–0.15.2: network analysis and the extended API in the
core, the MesNet chat in the core so MesNet frames no longer show up as APRS stations). Nothing changes in Home
Assistant's entities.

## [0.15.2] - 2026-12-06 (beta)

Core synced with the app's 2.2.2 beta (the MesNet chat in the core; MesNet frames no longer show up as APRS
stations). Nothing changes in Home Assistant's entities.

## [0.15.1] - 2026-12-06 (beta)

Core synced with the app's 2.2.1 beta (network analysis in the core: how the stations reach us by radio or the
internet; the core's API gains stations, network, packets and send). Nothing changes in Home Assistant's entities.

## [0.15.0] - 2026-12-05

Stable version: core synced with the app's 2.2.0 (with 0.14.1–0.14.2: the APRS OTA log can be uploaded to QRZ
Logbook and eQSL from the core). Nothing changes in Home Assistant's entities.

## [0.14.2] - 2026-12-05 (beta)

Core synced with the app's 2.1.2 beta (only its version); nothing changes in Home Assistant's entities.

## [0.14.1] - 2026-12-05 (beta)

Core synced with the app's 2.1.1 beta (the APRS OTA log can be uploaded to QRZ Logbook and eQSL from the core; the
panel has no buttons for it yet). Nothing changes in Home Assistant's entities.

## [0.14.0] - 2026-12-04

Stable release, the core synced with the app's 2.1.0 (everything of the 0.13.1–0.13.3 betas: only the core's
version changed). Nothing changes in Home Assistant's entities.

## [0.13.3] - 2026-12-04 (beta)

Core synced with the app's 2.0.3 beta (only its version); nothing changes in Home Assistant's entities.

## [0.13.2] - 2026-12-04 (beta)

Core synced with the app's 2.0.2 beta (only its version); nothing changes in Home Assistant's entities.

## [0.13.1] - 2026-12-04 (beta)

Core synced with the app's 2.0.1 beta (only its version); nothing changes in Home Assistant's entities.

## [0.13.0] - 2026-12-03

Stable release, the core synced with the app's 2.0.0: everything of the 0.12.1–0.12.18 betas (the app's core:
first-start and backup helpers, multiline weather-warning areas decoded with their objects, stations' tracks
kept for a day, message delivery states, the station telemetry and the rest). Nothing changes in Home
Assistant's entities.

## [0.12.18] - 2026-12-03 (beta)

Core synced with the app's 1.19.18 beta (only its version); nothing changes in Home Assistant's entities.

## [0.12.17] - 2026-12-03 (beta)

Core synced with the app's 1.19.17 beta (its version and the app's colour-scheme setting); nothing changes in
Home Assistant's entities.

## [0.12.16] - 2026-12-03 (beta)

Core synced with the app's 1.19.16 beta: stations' tracks are kept for a day (older parts thinned out) and a
setting for the map's trail length (used by the app); nothing changes in Home Assistant's entities.

## [0.12.15] - 2026-12-03 (beta)

Core synced with the app's 1.19.15 beta (only its version; the map counter change is in the app); nothing changes
in Home Assistant's entities.

## [0.12.14] - 2026-12-03 (beta)

Core synced with the app's 1.19.14 beta: the areas of weather warnings (APRS multiline objects) are decoded with
the object, and its comment is kept without the encoded outline; nothing else changes in Home Assistant's
entities.

## [0.12.13] - 2026-12-03 (beta)

Core synced with the app's 1.19.13 beta: the drawing order of imported offline maps (used by the app); nothing
changes in Home Assistant's entities.

## [0.12.12] - 2026-12-03 (beta)

Core synced with the app's 1.19.12 beta: message templates with variables (used by the app); nothing changes in
Home Assistant's entities.

## [0.12.11] - 2026-12-03 (beta)

Core synced with the app's 1.19.11 beta: fewer idle wake-ups (tracker, bulletins, TAK gateway), heard stations
saved only when they changed, slower retries for an unreachable Bluetooth TNC; nothing changes in Home Assistant's
entities.

## [0.12.10] - 2026-12-03 (beta)

Core synced with the app's 1.19.10 beta: APRS icon paths for TAK on the network, a byte counter on the TNC link
and safer TAK and VARA handling (used by the app); nothing changes in Home Assistant's entities.

## [0.12.9] - 2026-12-02 (beta)

Core synced with the app's 1.19.9 beta: file transfers over VARA sessions and VARA answering connect requests
(used by the app); nothing changes in Home Assistant's entities.

## [0.12.8] - 2026-12-02 (beta)

Core synced with the app's 1.19.8 beta: a CoT gateway for TAK on the network (used by the app, off unless switched
on); nothing changes in Home Assistant's entities.

## [0.12.7] - 2026-12-02 (beta)

Core synced with the app's 1.19.7 beta: the packet chat can be saved as text and deleted (used by the app);
nothing changes in Home Assistant's entities.

## [0.12.6] - 2026-12-02 (beta)

Core synced with the app's 1.19.6 beta:

- Fixes from a code review in the core (YAPP, Winlink, VARA, the BBS, the low-disk notice right after boot).
- The core can forget all heard stations at once (used by the app); nothing changes in Home Assistant's entities.

## [0.12.5] - 2026-12-02 (beta)

Core synced with the app's 1.19.5 beta:

- Messages know when a digipeater repeated them (heard back) and the retry gaps can be set.
- The fill-in digipeater waits 5 s and stays quiet when a wide digipeater repeated the packet first (viscous delay).
- Limits so nothing written by itself fills the disk (BBS log and messages, received files, recorded track), and a
  pause under 300 MB free.
- New core parts used by the app (packet log, aprsnets.com nets, ISS passes, radio paths, GPX/KML); nothing changes
  in Home Assistant's entities.

## [0.12.4] - 2026-12-02 (beta)

Core synced with the app's 1.19.4 beta: the APRS-IS connection can use a whole filter typed in instead of the radius
(the app's Settings › APRS-IS), and the core knows the app's start modes. Nothing changes in Home Assistant yet.

## [0.12.3] - 2026-12-02 (beta)

Core synced with the app's 1.19.3 beta: the core can back up its data folder into a zip and restore it (the app's new
Backup and restore); the settings know the app's daily-backup options. Nothing changes in Home Assistant – its own
backups already include the integration's data.

## [0.12.2] - 2026-12-02 (beta)

Core synced with the app's 1.19.2 beta:

- The BBS server reloads its users together with its settings, and checks a settings or users file before it is
  written; the app uses this for its new BBS settings, users and file editor. Nothing changes in Home Assistant.

## [0.12.1] - 2026-12-02 (beta)

Core synced with the app's 1.19.1 beta:

- Sturdier in many corners, thanks to a contributor: the BBS server (a typo in its files, Ctrl-Z, `LL 0`, user
  rights read strictly), Winlink (the telnet login, B2F proposals, the mailbox), VARA after an error, Direwolf, GPS
  sentences, YAPP file transfers, the APRSLink login challenge.
- The core can send messages without accents (for radios that show only plain letters) and reports when our
  message is acknowledged; neither changes anything in Home Assistant yet.

## [0.12.0] - 2026-12-01

Everything from 0.11.1 – 0.11.3, core synced with the app's 1.19.0:

- APRS OTA: the position for a chase goes the way the CHASE went – over the internet too, also without radio.
- Transmit stays as it was when the callsign changes: on stays on, off stays off.
- Sturdier packet connections: the wait for an answer grows with the digipeaters on the way and with each repeat
  in a row; a FRMR from the other side sets the link up again instead of leaving it hanging.
- Letters from older BBSes and nodes (CP852, ISO 8859-2, Windows-1250) read right, and ours go out in their code
  page too.
- NET/ROM frames are decoded in the monitor; the BBS tells a caller "All BBS lines are busy" when every line is
  taken.
- Sturdier input checks: nonsense numbers (NaN, infinity) refused or skipped, a bad Content-Length or a date at the
  end of the calendar no longer breaks the objects API.

## [0.11.3] - 2026-12-01

Core synced with the app's 1.18.3 beta:

- Letters from older BBSes and nodes: text that is not UTF-8 is read in the code page it reads best in (CP852,
  ISO 8859-2 or Windows-1250) and our text goes out in it too; a letter split between two frames no longer turns
  into "�".

## [0.11.2] - 2026-12-01

Core synced with the app's 1.18.2 beta:

- Sturdier packet connections: the wait for an answer grows with the digipeaters on the way and with each repeat
  in a row; a FRMR from the other side sets the link up again instead of leaving it hanging.
- NET/ROM frames are decoded in the monitor (the nodes' route lists, network packets).
- The BBS tells a caller "All BBS lines are busy" when every line is taken, instead of a silent refusal.

## [0.11.1] - 2026-12-01

Core synced with the app's 1.18.1 beta:

- APRS OTA: the position for a chase goes the way the CHASE went – by the internet too, also without radio.
- Transmit stays as it was when the callsign changes: on stays on, off stays off.
- Sturdier input checks: nonsense numbers (NaN, infinity) refused or skipped, a bad Content-Length or a date at
  the end of the calendar no longer breaks the objects API, an object can be renamed also with the most out.

## [0.11.0] - 2026-12-01

Everything from 0.10.1 – 0.10.6, core synced with the app's 1.18.0:

- Tabs in two groups: APRS first (APRS, APRSOTA, APRSThursday, bulletins), then packet radio (chat, terminal,
  monitor); the panel opens on APRS.
- The APRS map is drawn on the first visit (it could stay empty, without the base map).
- The panel loads its map files with its own version, so a proxy or browser cache cannot break it after an update.
- The bulletins and APRSOTA tabs no longer freeze the panel.
- Answers APRS queries (?APRS?, ?IGATE?, ?APRSP, ?APRSS, ?APRSD, ?APRST), at most once in 5 minutes per station.
- Non-Latin letters go out as UTF-8; sturdier AX.25, maps, routes and TAK; APRSOTA "@CALL QSL" and chase fixes.

## [0.10.6] - 2026-12-01

- The APRS map is drawn on the first visit again (it stayed empty, without even the base map). With nothing heard
  yet it shows Home Assistant's home.
- The map, symbol and world files are loaded with the panel's version, so a proxy or browser cache (Cloudflare
  keeps them for hours) can no longer give a new panel an old map, which stopped the panel from loading.
- Tabs in two groups: APRS first (APRS, APRSOTA, APRSThursday, bulletins), then packet radio (chat, terminal,
  monitor). The panel opens on APRS.

## [0.10.5] - 2026-12-01

- Panel no longer freezes on the bulletins or APRSOTA tab when Home Assistant cannot mark them read (it kept
  redrawing the tab and asking again).
- The Thursday tab is called APRSThursday in every language: that is its name.

## [0.10.4] - 2026-12-01

- Core synced with the app's 1.17.4 beta: answers APRS queries (?APRS?, ?IGATE?, ?APRSP, ?APRSS, ?APRSD, ?APRST,
  at most once in 5 minutes per station); keeps a day of each station's weather and telemetry; APRSOTA
  "waiting for QSL" ends with the activation.

## [0.10.3] - 2026-12-01

- Core synced with the app's 1.17.3 beta: own packets and RF-to-IS gating in UTF-8 (non-Latin letters no longer
  become "?"); AX.25 link recovery; safer offline maps, routes and TAK decoding.

## [0.10.2] - 2026-12-01

- Core synced with the app's 1.17.2 beta: KISS writes no longer interleave and a TNC or APRS-IS that fails right
  after connecting reconnects cleanly; our own packet gated back from the internet is ignored; APRSOTA
  "@CALL QSL" is logged with the chaser; spots above 1 GHz keep their frequency.

## [0.10.1] - 2026-11-30

- Core synced with the app's 1.17.1 beta (an APRSOTA host's "@CALL QSL" counts as a QSL, not a chase).

## [0.10.0] - 2026-11-30

Everything from 0.9.1 – 0.9.5: markers spread only from 500 m in, locator names no longer overlap; core synced
with the app's 1.17.0.

## [0.9.5] - 2026-11-30

- Core synced with the app's 1.16.5 beta (saved decimal settings are read back as numbers).

## [0.9.4] - 2026-11-30

- Core synced with the app's 1.16.4 beta.

## [0.9.3] - 2026-11-30

- Core synced with the app's 1.16.3 beta.

## [0.9.2] - 2026-11-30

- Core synced with the app's 1.16.2 beta.

## [0.9.1] - 2026-11-30

- **Markers spread out only from a 500 m scale in**: further out every station's marker is where the station is,
  over each other if so, without the grey lines.
- The locator grid's names no longer run over each other at the map's edge.
- Core synced with the app's 1.16.1 beta.

## [0.9.0] - 2026-11-30

- **APRS OTA log as ADIF**: the log's *Export ADIF* downloads an .adi file for other logbooks (times in UTC, mode
  PKT, SIG APRSOTA, callsigns without the SSID); tick *Band 2 m* to fill in the band (no frequency: it differs by
  region, and a QSO may have gone over the internet).
- **Worked once per op**: an op is ticked *Worked* only for the host's op on the air now; a host worked in an
  earlier op shows *in the log <date>*.
- Czech: "V éteru" instead of "Na vzduchu", *Zahájit operaci*, *Prodloužit operaci*.
- Core synced with the app's 1.16.0.

## [0.8.3] - 2026-11-30

- **The locator grid on the map**: the layers menu › *Locator grid (QTH)* – faint red lines of the Maidenhead
  locators with each square's name in its corner: fields (JN), squares (JN69) and, zoomed in, subsquares (JN69qr).
- Core synced with the app's 1.15.4 beta.

## [0.8.2] - 2026-11-30

- Core synced with the app's 1.15.3 beta: the engine records our own way (my_way.csv in the integration's folder,
  the last week) and carries the navigation and routes code; the panel does not use them yet.

## [0.8.1] - 2026-11-30

- **Station tags on the map, as chosen**: the map's layers menu › *Station tags* – under the callsign, speed and
  direction, altitude, weather (the temperature, as before) and how long ago the station was heard; only what the
  station sends. Kept in the browser, like the map's other choices.
- **Arrow the way a moving station goes**: a small red arrowhead at the symbol of a station heard moving in the
  last half hour (the symbol is not turned).
- The second line of a red or blue tag is white; "12 min" is no longer taken for the 2 m band's colour.
- Core synced with the app's 1.15.2 beta.

## [0.8.0] - 2026-11-30

- **APRS OTA in the panel**: its own tab, as in the app. Host an op (by radio), +30 min, who waits for your QSL and
  the QSL to each, the end; who is on the air (asked anew by itself when the list is old) with the distance, the
  minutes left and those already worked; chase an op; the log with what it adds up to and the awards; the talk with
  the bot with each message's state. The tab shows how many of the bot's answers came while you were away.
- Fixed: the bulletin screen could not send, stop, delete or mark bulletins read (its commands were not registered).

## [0.7.2] - 2026-11-30

- Core synced with the app's 1.15.1 beta: the APRS OTA log (every QSO and the bot's awards kept in the engine's
  state), ops already worked and the bot's unread answers remembered; TAK understands ATAK with the UV-CORE plugin
  (BTECH UV-PRO radios); the app's new settings (aprs.fi map symbols, *Use a TNC*, trail colours) are carried in the
  config, the panel keeps its own look.

## [0.7.1] - 2026-11-29

Everything from the 0.7.0 pre-release (heard stations kept over a restart, how old the stations shown may be, tags
coloured by how a station was heard) and:

- Core synced with the app's 1.14.0: APRS On The Air (the OTA bot) in the engine, not in the panel yet.

## [0.7.0] - 2026-11-29

- **Stations heard are remembered** over a restart of Home Assistant or an update (those heard in the last day,
  in /config/aprs_kiss/heard.json, saved every 5 minutes and at the stop).
- **How old the stations shown may be** (a clock button on the map's bar): heard in the last 30 min, 1, 2, 6 or
  24 h, or all – 2 h at first, remembered; the heard stations table follows it.
- **The tag says how a station was heard** in the last hour: green by radio only, light green by radio and from
  the internet, white from the internet only; your own station's tag is red and a tracked callsign's blue, both with white letters. *Coloured tags* in
  the map's layer menu switches it off.
- Core synced with the app's 1.13.5 beta.

## [0.6.1] - 2026-11-29

- **Map filter: Show objects** (ticked at first) instead of 0.6.0's "objects only": untick it and all APRS objects
  leave the map, whatever the other filters.
- Core synced with the app's 1.13.0.

## [0.6.0] - 2026-11-29

- **Which device a station sends with** (Kenwood TH-D75, APRSdroid, Yaesu FTM-400DR…) in the station list and the
  station's popup on the map, by its destination (tocall) or Mic-E code, from the APRS device identification
  database (aprs-deviceid, CC BY-SA 2.0; a copy comes with the integration).
- **Map filter: objects only** (repeaters, events, places put on the map as APRS objects), with the other kinds.
- Core synced with the app's 1.12: APRS objects of our own and "who hears me" in the engine (not in the panel yet),
  digipeated frames counted as sent, T# packets as telemetry.

## [0.5.0] - 2026-11-28

- **Station telemetry** (a card in Settings): for a digipeater or an iGate, every 10, 20, 30 or 60 minutes the packets heard by radio, digipeated, gated radio → internet and internet → radio, and the farthest station heard directly (without a digipeater) in km – plus digipeater, iGate, APRS-IS and Transmit on/off – as APRS telemetry over the internet, by radio or both. aprs.fi draws graphs of them (a link in the card).
- Core synced with the app's 1.10.0.

## [0.4.0] - 2026-11-27

- **The same engine as the APRS & Packet app** (copied into `core/` by `tools/sync_core.py`), so fixes and new features come to both. The message history moves from Home Assistant's storage to `/config/aprs_kiss/state.json` by itself.
- **Map**: each station is its APRS symbol on a light disc with its callsign; stations that would cover each other move apart with a thin line to where they really are; **trails** (the last half hour); **filters** (weather stations, moving stations, repeaters, road incidents); **repeaters show their frequency**, band and digital mode; APRS **objects** are places of their own; impossible jumps in a track start it again.
- **Offline maps**: a basic map bundled (borders, motorways and roads, towns, peaks) and your own raster maps (MBTiles, PMTiles, RMaps, a ZIP of tiles, or a .zip/.7z of them) uploaded in Settings or copied into `/config/aprs_kiss/maps`. The map's layer button switches between online, your maps and the basic one.
- **One switch "Send over the internet too"** (APRS-IS card): the position (button, regular) and messages go to APRS-IS as well; messages can still choose radio, both or internet.
- **Digipeater** (fill-in or wide, aliases), **USB GPS** (NMEA) as our position, **#APRSThursday** tab, **BBS SERVER** and **TAK** modes (each instead of APRS, switched on with a safety sentence).
- **Spot** (APRS tab): self-spotting a SOTA, POTA, WWFF, SIOTA, GMA, WCA, IOTA or lighthouse activation through APRS2SOTA, Camilla (DL0QW-12) or APSPOT, checked and shown before it goes – the same as in the app.
- **Services** (APRS tab): FIND, REPEAT, WXNOW, UTC, satellite passes (9M2PJU-4) and e-mail (MAILMY), one click puts the command in the message line.
- Core synced with the app's 1.7.0: each weather station keeps the time of its weather report (not just of its last packet), callsigns and web links are found in message texts, and the app's units (km or miles, °C or °F, hPa or inHg) and weather-around-you helpers are in the core for the panel to use.
- **Bulletins** (a tab of its own): APRS bulletins and announcements from the stations around you – heard by radio always, from APRS-IS when the sender is within 50, 150 or 500 km (or from anywhere) – marked NEW until seen; and your own bulletin or announcement, repeated by itself (after 1, 5 and 10 min, then every 20 min, an announcement every hour) for 1–48 hours or until stopped.
- **Position privacy** (a card in Settings): the position less exact – about 200 m, 2 km, 20 km or 110 km (APRS position ambiguity) – and speed and course, altitude left out if wished; EMERGENCY always exact.
- Core synced with the app's 1.9.0: **position privacy** in the core (a less exact position – about 200 m to 110 km – and speed, course and altitude left out if wished; EMERGENCY always exact), **bulletins** received by radio and from APRS-IS (the server is asked for them) and kept with the history, Mic-E with EMERGENCY, Winlink (APRSLink) login helpers, and frames described in a few words for lists.
- A serial TNC that is not there or does not answer is said plainly (not there, not answering, not allowed – the dialout group) instead of a bare "Could not configure port".

## [0.3.8] - 2026-11-22

- Chat shows only text meant for people: frames to CQ, QST, ALL or your own callsign. Automatic frames, such as a digipeater's "DX de …" report of the farthest station it heard or station IDs, stay in the monitor.

## [0.3.7] - 2026-11-22

- Third-party packets (`}`), which an iGate uses to put an internet station on the air, are now unpacked: the station inside shows on the map at its position, with *iGate OK0XYZ* in its popup and in the station list until your radio hears it directly.
- Messages for you that an iGate relays from the internet by radio are now received and acknowledged (the ack goes back by radio for the iGate to pass on). Before, they were dropped unless APRS-IS was also connected.
- Monitor: the radio's frames are kept apart from APRS-IS lines, so with *From the internet (APRS-IS)* switched off a busy APRS-IS feed no longer pushes them out of the history.

## [0.3.6] - 2026-11-19

- The *APRS-IS connected* sensor no longer carries the line and iGate counters (lines in and out, RF→IS, IS→RF, messages). They grew with every packet heard, and each change was a new row in Home Assistant's database (about 3,700 a day, while the connection itself changed a few times in ten days). The sensor keeps the server, the host and the last error; the counters stay in the panel's Settings.

## [0.3.5] - 2026-11-19

- Settings: new *TNC connection* card at the top: network (address and port) or USB / serial port, picked from the ports found on the Home Assistant machine (Search again; *Other* to type a path) with the speed. Saving restarts the integration with the new connection. The card also shows whether the TNC is connected and the last error.
- The setup step for a serial TNC lists the ports found (the stable /dev/serial/by-id/… name first) instead of a bare text field, and the speed defaults to 115200.
- *Reconfigure* in Settings → Devices & services changes where the TNC is (network or USB / serial) without removing the integration.

## [0.3.4] - 2026-11-17

- Settings: the licence sentence field showed even with APRS-IS already on; it appears again only while switching APRS-IS on.
- README: installing from the Home Assistant Marketplace, with a button that adds the repository in one click.
- New Settings screenshots.
- Settings: *Send it regularly over the internet too (APRS-IS)* under the position interval. The regular position goes by radio while Transmit is on, and to APRS-IS only with this box ticked (before, it always went to APRS-IS when connected). Off by default. The *Send position* button still goes both ways.

## [0.3.3] - 2026-11-16

- Stations from APRS-IS: when several iGates send the same packet within a minute, the first copy is kept (later copies often carry an iGate's own additions, such as LoRa signal reports that break the weather data); packets received with bit errors no longer overwrite a station's comment, weather or position.
- APRS-IS lines are read as UTF-8 (Latin-1 as a fallback), so accented letters in comments show correctly.
- No lone 🌡 for a station without weather data.
- APRS map: the station popup is smaller (it scrolls inside when long) and the map moves so it stays clear of the zoom buttons; on a phone it no longer covers the map.

## [0.3.2] - 2026-11-16

- Chat is plain packet chat, nothing of APRS: no *To* and *via* fields, the text goes out as it is (no `CALL:` prefix, your callsign is the frame's sender) in a UI frame to `CQ`, direct, without digipeaters. APRS packets never appear in the chat, so the *Show APRS packets* switch is gone.
- APRS-IS is off by default, and switching it on asks you to type *I hold a valid amateur radio licence* (*mám platnou radioamatérskou licenci*); the integration checks it too. An installation that had APRS-IS on without this statement starts with it off.
- APRS tab on a phone: the message form and the map stay in place under the header; only the messages and stations heard scroll below them.
- APRS-IS packets show in the Monitor, marked `[IS]` (received and sent), and their stations on the map and in *Stations heard*, marked 🌐 and purple until the radio hears them itself. The *Stations heard* sensor still counts only stations heard by the radio, and the iGate decides who is local by the radio alone. Tracked callsigns also follow positions from APRS-IS.
- APRS tab: new packets only refresh the lists and the map markers. The map keeps the zoom and position you chose (also after switching tabs), the lists keep their scroll, and a message being typed is not lost.
- Monitor: a *From the internet (APRS-IS)* switch shows or hides the `[IS]` lines (remembered in the browser).
- APRS messages: choose 📻 Radio or 🌐 Internet (APRS-IS) next to the message in the panel (remembered; radio by default while transmitting is on); retries go the same way. The `send_message` service has a `via` option: `radio`, `internet` or `both` (default, as before).
- Settings: as soon as something changes, *Changes are not saved yet: press Save* appears and the Save button is highlighted, so a change (such as switching APRS-IS off) isn't left unsaved by mistake.
- After an update a banner at the top says a new version is installed, with a *Reload page* button (as in MeshCore Chattx): no need to close the Home Assistant app. It is checked when Home Assistant reconnects after its restart and when the app comes back to the foreground.
- The panel keeps receiving live updates after you open another page of Home Assistant and come back.

## [0.3.1] - 2026-11-16

- Settings: a clear *APRS-IS password (passcode)* field with Show/Hide; empty means computed from the callsign.
- The panel works well on a phone:
  - the header with the ☰ button (opens Home Assistant's sidebar), the TNC and Transmit status and the tabs always stays on top; the panel is pinned to the screen and only the content below the header scrolls;
  - with the on-screen keyboard open (Chat, Terminal) the panel fits the visible part of the screen (as in MeshCore Chattx): the input sits right above the keyboard, the latest lines above it;
  - Settings is a gear icon at the end of the tab bar, so all tabs fit;
  - forms take one column and never get wider than the screen, inputs don't make iOS zoom, the APRS map and message list fit the screen.
- No error when the panel script is loaded twice (e.g. the app kept an older copy).
- New screenshots, including a phone, light and dark.

## [0.3.0] - 2026-11-16

- Settings tab: callsign and SSID with the usual meaning of each SSID, the APRS icon from the 30 most common symbols, comment, path, a regular position beacon (every N minutes, at least 10), tracked callsigns, incoming connections, TX delay. Saving restarts the integration with the new settings.
- APRS-IS: login with the passcode computed from the callsign (not shown), a range filter around home, reconnecting by itself. Messages to you from the internet arrive in Home Assistant and are acknowledged over the internet; your own packets go to APRS-IS too, so messaging works through the internet also with transmitting off.
- iGate: RF → APRS-IS following the iGate rules (no NOGATE, RFONLY, TCPIP, TCPXX, queries or third-party internet traffic), and APRS-IS → RF for messages to stations heard on RF in the last 30 minutes, in the third-party format. Both off by default.
- Entity *APRS-IS connected* with the server and counters.
- New screenshots including Settings, light and dark.

## [0.2.1] - 2026-11-16

- The whole panel follows Home Assistant's theme, light or dark: the terminal, the monitor and the map labels no longer have fixed dark colours.
- New screenshots of all four tabs, light and dark (the README shows the one matching your GitHub theme).

## [0.2.0] - 2026-11-16

- Everything the panel uses comes from Home Assistant: Leaflet is bundled with the integration, and map tiles come through Home Assistant's tile proxy (`/api/map_tiles`, HA 2026.11+) instead of the browser fetching CDN files and OpenStreetMap tiles itself (which OpenStreetMap blocked).
- Chat tab: type and press Enter, the text goes to everyone as an unproto UI frame starting with your callsign; everything others type on the frequency is listed below (APRS packets hidden unless switched on).
- README: automations from a tracked station entering a zone.
- Simulator: plain-text CQ traffic and replies to chat.

## [0.1.1] - 2026-11-16

- Requirement aprslib as a minimum version (aprslib>=0.7.2), as Home Assistant requires for packages it also uses.

## [0.1.0] - 2026-11-16

First release.

- KISS TNC over TCP or a serial port, reconnecting by itself (radios may reset their USB port at key-up).
- APRS: receive and decode (aprslib) positions, Mic-E, weather, status, objects and messages; messages to us are acknowledged; send messages repeated until acknowledged, position and status; duplicates from digipeaters are dropped; transmit limits.
- Packet radio terminal: AX.25 v2.0 connected mode (window 4, retransmission, REJ, idle check), unproto text, optional incoming connections.
- Panel "APRS & Packet": terminal, frame monitor, APRS with a map of stations heard, messages and weather.
- Entities, services (send_message, send_position, send_status, send_unproto) and events (aprs_kiss_message, aprs_kiss_packet).
- KISS serial ↔ TCP bridge (Python standard library) with a systemd unit, and a simulated TNC for testing without a radio.
