# Changelog

## 1.0.39 — 2026-12-21

Fix for the USB player (Raspberry Pi) installer.

- **The live spectrum on the TV player survives an update of the USB player.** The installer (`player/install.sh`) rewrote
  `mpd.conf` from its template at every run, which removed the `spectrum` output that `player/spectrum/install.sh` adds:
  after an update of the Pi the TV full-screen player's spectrum analyser stopped (the server logged "MPD has no output
  named 'spectrum'"). The installer now puts the block back, and the installer test in CI runs it twice to check.
  A Pi already updated needs `player/spectrum/install.sh` run once more.

## 1.0.38 — 2026-12-13

Qobuz and Tidal get a much richer home, with the sign-ins and searches that go with it. (Version 1.0.37 was never published: its work is in this release.)
Unofficial, as for the rest of Qobuz: your own account, for your own listening.

### Qobuz
- **Qobuz search: artists before tracks.** The results now read Albums, Artists, Tracks, Playlists (the artists were far down, after a long track list), in the Qobuz tab's search and in the main search.
- **A richer Qobuz home.** The Qobuz tab now has three views under its title: *Home*, *Our picks* and *For you*.
  Home: new releases, Qobuz playlists (with their tag), ideal discography, playlists by category (tiles), new releases
  from the artists you follow, and artists to follow (with a Follow button that adds them to your Qobuz favourites).
  Our picks: album of the week, Qobuzissimes, press awards, most streamed. For you: similar to one of your artists, and
  albums of another. Every shelf has a "See all" page. A shelf Qobuz refuses or leaves empty is simply not shown; Qobuz
  offers no weekly mix to third-party apps, so there is none. The editorial shelves come from one request.
- **A much richer "For you" view.** It now opens with "Your selection right now", a big card with a Listen button that builds a
  mix when you press it (the radio of one of your artists blended with top tracks of the others; nothing is requested before).
  Under it: recently listened albums, then "Because you follow <artist>" and "Similar to <artist>" for several artists
  (round cover and name in the header), and your favourite albums. Artists come from what you listen to on Qobuz (tracks played
  for at least 30 seconds, recent ones counting most, kept on this server only) and from your library's recent plays, completed
  by the artists you follow; they rotate every day among your top eight. At most 12 requests to Qobuz for the whole view, kept
  6 hours. Without any history the followed artists are used.
- **Qobuz artist, playlist and album pages can be played like Tidal's.** The artist page has a *Play the popular tracks* button
  (the playable ones, in order, from the first); playlists and albums get a shuffle button next to *Play*.
- **Qobuz artist page: *See all* and favourite hearts.** The popular tracks show the first five with a *See all* button that opens
  the whole list Qobuz gives for the artist (Play and shuffle, same row menus). A small gold heart marks the tracks that are in
  your Qobuz favourites, on artist, album and playlist pages; the row menu toggles it as before.
- Test fix: a test no longer rejects the one text that names Tidal and Qobuz on purpose (the shared track cache).
- Fix: the "Album of the week" shelf was silently missing (Qobuz refuses that type on the old call); it now uses its own list.
- Artist pictures of Qobuz now show (round cards, similar artists).

### Both services
- **Track cache: no more false "not writable".** The cache's write test used one file name for every request: two requests testing at the same moment made the second fail and the folder was reported as not writable (Tidal and Qobuz playback then refused to start, for a minute or more, typically just after a restart). Each check now uses its own file.

### Tidal
- **A richer Tidal home.** The Tidal tab now opens on two views under its title: *For you* (the shelves of Tidal's own home: shortcuts, Essentials,
  recently played, your mixes and daily discovery, your listening history recaps, forgotten favourites, suggested new albums and tracks, user playlists,
  genre shelves, personal radios, your favourite artists...) and *Staff picks* (the editorial home). Each shelf is shown as Tidal sends it, in its order;
  a shelf Tidal refuses or leaves empty is simply not shown, and every shelf that has more has a *See all* page. A view costs one request to Tidal and
  is kept 6 hours. Titles are asked in French when the page is in French (and translated when Tidal answers in English).
- **Tidal search home.** In Search, the Tidal filter now opens on genres, moods and decades (chips with *See all*) and the ways to browse (new releases,
  top, Hi-Res); a chip opens that genre, mood or decade as a page of shelves. Search results read Albums, Artists, Tracks, Playlists.
- **Tidal Collection.** The favourites are now the *Collection*: Mixes & Radio, Playlists, Albums, Tracks, Artists and Recent activity, each with its count.
  The new releases of your artists (one request per artist) are only gathered when you open that page.
- **Each service has its own search inside its tab.** The Tidal tab's search button opens *Search Tidal* (genre, mood and decade chips, browse rows, then
  the results Albums, Artists, Tracks, Playlists as you type); landing pages and *See all* stay in the tab and going back keeps what you typed. The Qobuz tab's
  search page was already its own; its empty state now offers your favourites and purchases. In the general search, the Tidal and Qobuz filters show that
  service's results grouped, with an *Open Tidal search* / *Open Qobuz search* link carrying your text (with nothing typed, choosing the filter opens the
  service's search page directly). The artist link under a Tidal or Qobuz track now searches inside that service.
- Test fix: the Tidal texts test accepts the one text that names both services on purpose (the shared track cache).

## 1.0.36 — 2026-12-13

- **Settings: section titles are readable again.** In Settings (Services, Players, Library, Sound, Radio, Remote, General...)
  the titles ("Tidal", "Qobuz", "Compte Qobuz", "Cache des morceaux"...) were smaller and lighter than the field labels
  under them, so the sections were hard to find. Titles are now 17.5 px, semi-bold, full colour, with a thin line above;
  field labels are a little smaller and softer, and help text is muted. Styling only; no text or behaviour changed.

## 1.0.35 — 2026-12-13

- **USB DAC firmware update notice.** Settings > General > Updates now shows the USB DAC's firmware when the DAC runs this
  project's firmware: "Installed 3.40 · 3.42 is available" with an *Update the firmware* button (a dot appears on the
  Settings entry too). The button opens a confirmation (OPPO on its USB input and nothing playing, music paused for about a
  minute, do not unplug) and then runs the same firmware write as the setup assistant, with the same progress steps. When
  it is up to date the line only says so. Nothing is shown with OPPO's own firmware (the setup assistant still offers the
  install), with no USB player, or when the DAC is not seen. The latest version comes from the firmware release the server
  already fetches once a day; the installed one from the USB player's agent. The write itself is the existing one (the same path
  wrote the 3.42 test builds over a running 3.40); the line, the button and the confirmation are new. When a Denon is configured as the volume control, it is muted for the write and
  unmuted about two seconds after it ends, whatever the outcome (only if the write muted it; its volume is never touched;
  a mute left by a restart in the middle is undone at the next start). Without a Denon nothing amplifier-related is
  touched or mentioned.
- **Track cache block.** The cache size, folder and status line moved out of the Tidal card into their own block, *Track
  cache (Tidal and Qobuz)*, since Qobuz tracks use the same folder and limit. The Tidal and Qobuz cards point to it. The
  settings and environment names are unchanged (TIDAL_CACHE, tidal_cache_gb...); the block stays editable with Tidal off.

## 1.0.34 — 2026-12-13

Qobuz joins Tidal, and both sign-ins are simpler. Unofficial: Qobuz has no public programme for individuals, so this
uses your own account for your own listening, may stop working if Qobuz changes its service, and is used at your own
risk. Nothing of Qobuz's is shipped with the project: the server finds what it needs when you sign in, on your machine.

- **Qobuz tab** (appears once you are connected, off otherwise): home, search (also from the main search: chips *All /
  My library / Tidal / Qobuz*), albums with their quality badges and credits, artists, playlists, favourites and
  purchases (add and remove with the heart), track, album and playlist menus (*Play now*, *Play next*, *Add to the queue*),
  artist and track radios, endless play when the queue is Qobuz. Hi-res FLAC plays on the USB player through the same
  path as Tidal (queue, cache, cover and artist links on the playing page, the TV page).
- **Simple Qobuz sign-in** (Settings, *Services*): one button, *Sign in with Qobuz*; you log in on Qobuz's own page and
  the page comes back to the server by itself (when your browser reaches it by its network address; otherwise paste the
  address you were sent back to). The server keeps only the token and your name, never a password. The application number
  and the signing secret are found by the server (Advanced keeps the manual fields and the token paste). A *Test* step
  shows the account, the plan, the best quality, and proves playback with an album, a track, a Qobuz address or a track
  picked for you ("Playback: signature accepted (FLAC 24 bits / 96 kHz)"). An optional `qobuz.json` in the data folder can
  hold the application number, the secret or the token. Qobuz's password sign-in has been refused by Qobuz since spring
  2026; it stays under Advanced only for the cases where it works.
- **Tidal sign-in, clearer**: a four-step guide (open the Tidal login, sign in, copy the address of the "Oops / Page not
  found" page that Tidal then shows, paste it: it is sent by itself), the field takes focus when you come back to the
  tab, and an expired code says so with a *Start again* button. Tidal does not accept any return address but its own,
  so the paste step stays.
- **Texts**: each service's card names its own service (a Qobuz step no longer said "Tidal"); a test checks it.
- The DAC firmware 3.42 (separate project, USB DAC 7.1) makes 768 kHz stereo from the USB player clean: the "known limits"
  of 1.0.33 about 768 kHz no longer apply with it.

## 1.0.33 — 2026-12-11

A new look for the page, the DXD format, WavPack files, and fixes found while using it. The Android app goes to 1.0.16.

- **New look for the web page** (same structure and data, only the style changes): the Onest font, calmer translucent panels over the blurred cover backdrop, a floating rounded tab bar on phones and a floating side panel with a gliding hover highlight on computers, sentence-case labels instead of small capitals, the library figures folding under a *Library* line on the home page (the state is remembered), and the album page with a light Play button, glass round buttons and chips. Onest is under the SIL Open Font License (`fonts/OFL-onest.txt`).
- **Signal chain, simpler**: each stage shows only the format, the frequency and the channels ("FLAC 24/352,8" and "5.1"), and the OPPO stage is called "OPPO DAC" when the USB player plays. The details sheet keeps every row. Alerts (sound cut, amplifier in standby or off) keep their text.
- **DXD**: albums of PCM at 24 bits or more and 352.8 kHz or more (24/352.8, 24/384, 32/384, 32/705.6, 32/768) are labelled DXD on their cover and on the album page, and can be filtered (a *DXD* chip after *Hi-res*, shown only when the library has some).
- **WavPack**: the rate, bits, channels, length and APEv2 tags of `.wv` files are read, so they get their channel layout, the Hi-res and DXD marks and their tags (a `.wv` read before is read again).
- **Amplifier input follows the album at once**: with the USB player, the Denon goes to its multichannel or stereo input as soon as an audio-file album is started (from its channel layout) instead of about ten seconds later when the stream plays, and asks again when MPD has not given the stream's format yet (a 5.1 album started right after a stereo one could stay on the stereo input). A Denon that stops answering is shown without a state (not "on") and the connection is made again.
- **The player's own TV page**: the same look (Onest for what the server draws, sentence-case labels, filled format pills), the signal chain as one glass card, and a tab's content follows the cursor after 1 s of rest instead of 0.45 s (each switch loaded a full-screen background and covers, and made the next key wait for seconds).
- **Android app 1.0.16 (versionCode 21)**: Android Auto's now-playing screen shows the artist ("Artist — Album") and the file's quality ("FLAC 24/96", also on the subtitle line because many head units hide the description), a *Resume* row opens Home, and an album opens its page instead of playing at once. These were checked in a car, but the 1.0.15 app did not contain them. Install it over the previous one, or from *Settings > Updates*.
- **Known limits, said plainly**: at 768 kHz the USB DAC crackles with the USB player (24/768 FLAC), while 705.6 kHz and 384 kHz are clean; the cause is not found yet, so keep such files at 705.6 kHz or below for now. `.wv` files with no length in their header show no duration.

## 1.0.32 — 2026-12-09

The first final version: the "-beta" is dropped. Android Auto is checked in a car, the phone's offline mode is fixed, and several features are now checked on real hardware.

- **Android Auto, checked in a car**: OPPO USB Music shows in the Android Auto launcher with four tabs, *Home* (Recently played, with covers), *Downloaded*, *Library* and *Radio stations*. The playback screen shows the title, the cover, the progress, previous / play-pause / next, a heart for the album, "Radio from this track" (endless play from the current track) and the queue ("File d'attente" in the French interface). The voice command "Hey Google, play <artist> on OPPO USB Music" worked. It plays your music from the phone, never the OPPO at home.
- **Setting needed in Android Auto** (the app is not installed from the Play Store, and Android Auto hides such apps by default): in Android Auto's settings tap *Version* about ten times to switch on developer mode, open *Developer settings* and tick *Unknown sources*. Android Auto can reset this setting (an update, clearing its data); if the app disappears from the car, tick it again. The full steps are in the 1.0.30-beta notes below and in the README.
- **Offline mode fixed (page and Android app 1.0.15)**: the page now follows the phone's connectivity. In airplane mode, or with no network, it shows a yellow banner, a "Server unreachable" badge and a *Downloaded* button, and it reloads by itself when the network returns; no error screen is shown while the page is displayed. The app renews its stored copy of the page each time it is opened at home (it never did, so an old copy could be shown), and tells the page whether the phone is online (`OppoMusic.online()`).
- **The Android app, 1.0.15** (final, no "-beta"; versionCode 20): the offline fixes above. Install it over the previous one, or from *Settings > Updates*.
- **Checked on real hardware since the betas** (one UDP-205, one Raspberry Pi with MPD, one phone, one car): radio over 4G, radio genres and *Explore* away from home, the 5.1 spectrum, the title now playing on radio stations (on the TV and on the phone), Android Auto in a car, and the offline banner in airplane mode.
- **Known limits, said plainly**:
  - The offline banner was seen in airplane mode, but the full home page offline needs one opening with a network first (the app keeps a copy of the page from that opening).
  - Not tried on a real device: shuffle and the album page's downloads away from home, the gapless engine on a phone, smart lists on a phone, opening the app at the edge of the Wi-Fi range, and *Listen later*.
  - In the spectrum, DSD64 bars sit lower than PCM bars.
<!-- fr
Première version finale : le « -beta » disparaît. Android Auto est vérifié dans une voiture, le mode hors ligne du téléphone est corrigé et plusieurs fonctions sont maintenant vérifiées sur du vrai matériel.

- **Android Auto, vérifié en voiture** : OPPO USB Music apparaît dans le lanceur d'Android Auto avec quatre onglets, *Accueil* (Écoutés récemment, avec les pochettes), *Téléchargés*, *Bibliothèque* et *Stations de radio*. L'écran de lecture montre le titre, la pochette, la progression, précédent / lecture-pause / suivant, un cœur pour l'album, « Radio de ce titre » (lecture infinie à partir du titre en cours) et la file d'attente. La commande vocale « Dis Google, mets <artiste> sur OPPO USB Music » a fonctionné. La musique jouée est celle du téléphone, jamais l'OPPO de la maison.
- **Réglage nécessaire dans Android Auto** (l'application ne vient pas du Play Store et Android Auto masque par défaut ces applications) : dans les réglages d'Android Auto, touchez *Version* une dizaine de fois pour activer le mode développeur, ouvrez *Paramètres pour les développeurs* et cochez *Sources inconnues*. Android Auto peut remettre ce réglage à zéro (mise à jour, effacement de ses données) ; si l'application disparaît de la voiture, cochez-le de nouveau. Les étapes complètes sont dans les notes de 1.0.30-beta ci-dessous et dans le README.
- **Mode hors ligne corrigé (page et application Android 1.0.15)** : la page suit maintenant la connectivité du téléphone. En mode avion, ou sans réseau, elle affiche un bandeau jaune, une pastille « Serveur injoignable » et un bouton *Téléchargés*, et se recharge toute seule au retour du réseau ; aucun écran d'erreur n'apparaît tant que la page est affichée. L'application renouvelle sa copie de la page à chaque ouverture à la maison (elle ne le faisait jamais, une vieille copie pouvait donc s'afficher) et indique à la page si le téléphone est en ligne (`OppoMusic.online()`).
- **L'application Android 1.0.15** (finale, sans « -beta » ; versionCode 20) : les correctifs hors ligne ci-dessus. Installez-la par-dessus la précédente, ou depuis *Réglages > Mises à jour*.
- **Vérifié sur du vrai matériel depuis les bêtas** (un UDP-205, un Raspberry Pi avec MPD, un téléphone, une voiture) : la radio en 4G, les genres de radio et *Explorer* hors de chez soi, le spectre 5.1, le titre en cours des stations de radio (sur la télé et sur le téléphone), Android Auto en voiture et le bandeau hors ligne en mode avion.
- **Limites connues, dites franchement** :
  - Le bandeau hors ligne a été vu en mode avion, mais l'accueil complet hors ligne demande une première ouverture avec réseau (l'application garde une copie de la page prise à cette ouverture).
  - Pas essayés sur un vrai appareil : l'aléatoire et les téléchargements de la page album hors de chez soi, le moteur sans coupure sur un téléphone, les listes intelligentes sur un téléphone, l'ouverture de l'application en bordure du Wi-Fi et *Écouter plus tard*.
  - Dans le spectre, les barres DSD64 sont plus basses que celles du PCM.
-->

## 1.0.31-beta — 2026-12-06

The OPPO Music page on the TV gets a full-screen player with a live spectrum, and the phone's player page away from home now matches the one at home.

- **Full-screen player on the TV** (OK on the *Now playing* card, or by itself after 2 minutes without a key; `TV_AUTOFULL_S` changes the delay, 0 turns it off): the cover, the title, the artist and album, the time and the progress over the full screen, with no banner. Three looks on the yellow key, **D** (default), **C** and **G**, chosen from the mock-ups; the choice is kept. The page shifts by a few pixels from time to time against burn-in, and says when the amplifier is off. It needs the player patch (1.5.9 or newer; 1.5.22 for everything below).
- **Live spectrum** (off by default; needs player patch 1.5.22 with OMUSIC, and a Raspberry Pi playing through MPD): bars that follow the music, in the three looks, 40 to 48 thin segmented bars (the Zidoo look). The path: MPD's `spectrum` fifo output (disabled until used) → a small forwarder service on the Pi → the server (FFT, 48 bands on a logarithmic scale, a delay so that the bars meet the sound) → UDP datagrams to the player, 25 a second. To turn it on: `player/spectrum/install.sh` on the Pi (it backs up `mpd.conf`, restarts MPD only when nothing plays, and `rollback.sh` undoes it), then an empty file `spectrum.on` in the server's data folder and `sh omenu.sh spectrum on` on the player. `spectrum.conf` in the data folder sets `delay=` (seconds, 0.3 is a good start), `dsd=64` (also analyse plain DSD64 files, `.dsf` and `.dff`) and `dsd_gain=` (dB, raises DSD levels, which come out lower). It exists for what MPD plays through the Pi: not for AirPlay, Roon, Spotify or Tidal Connect to the DAC, and not for SACD images or DSD128 and more, where the page says so in a sentence instead of drawing bars. See [docs/spectrum-install.md](docs/spectrum-install.md), [docs/spectrum-protocol.md](docs/spectrum-protocol.md) and [docs/spectrum-study.md](docs/spectrum-study.md).
- **The phone's player page, away from home, as at home**: the controls are on screen again (an empty lyrics area pushed them off), the queue is the button right of the transport and opens a bottom sheet with *Clear*, the format chips and a *Remote · 4G* pill sit under the title, and the time left is shown. The signal chain is four boxes (Source, Server, Network, Phone) with a *Converted* or *Native* badge and a *Details* link; the sentence, the cache, the mixing rate and the measured speed are in the details sheet only. A hybrid SACD or a multichannel file shows the stereo 2.0 the phone receives (no multichannel away from home: no tile, filter, badge or list). An album has *Shuffle* and a download icon on every track. An offline banner replaces the misleading counts.
- **Radio away from home, as at home**: genres, *Explore* (by country, genre and quality), search, a heart on the station that plays. Favourite stations are kept on the phone and merged with the home's, and nothing is written on the server from outside. The remote listener has three new read-only lists for it (`GET /r/v1/radio/stations` with `list=genre`, `explore` and `countries`).
- **Home**: a banner proposes turning remote access on when it is off.
- **The phone's mini-player**: the cover is a disc that turns while the music plays and stops on pause.
- The Android app is unchanged.
- **Honest status**: tried on real hardware (one UDP-205, one Raspberry Pi with MPD, one phone): the full-screen looks, the spectrum with PCM and DSD64 files, its delay, the screen saver (woken by a playback, held off while playing), the phone's player page and its signal chain away from home, the mini-player disc. Not tried yet: the offline banner in airplane mode, the radio genres and *Explore* away from home, the album page's shuffle and downloads away from home, and the spectrum with 5.1 files. DSD64 bars come out lower than PCM bars even with `dsd_gain`.
<!-- fr
Le lecteur plein écran de la page OPPO Music sur la télé gagne un spectre en direct, et la page lecteur du téléphone hors de chez soi ressemble maintenant à celle de la maison.

- **Lecteur plein écran sur la télé** (OK sur la carte *En cours*, ou tout seul après 2 minutes sans touche ; `TV_AUTOFULL_S` change le délai, 0 le supprime) : pochette, titre, artiste et album, temps et progression sur tout l'écran, sans bandeau. Trois aspects sur la touche jaune, **D** (par défaut), **C** et **G**, choisis sur les maquettes ; le choix est gardé. La page se décale de quelques pixels de temps en temps contre le marquage de l'écran, et dit quand l'amplificateur est éteint. Il demande le patch du lecteur (1.5.9 ou plus ; 1.5.22 pour tout ce qui suit).
- **Spectre en direct** (désactivé par défaut ; demande le patch 1.5.22 avec OMUSIC, et un Raspberry Pi qui joue par MPD) : des barres qui suivent la musique, dans les trois aspects, 40 à 48 barres fines segmentées (le style Zidoo). Le trajet : la sortie fifo `spectrum` de MPD (désactivée tant qu'on ne s'en sert pas) → un petit service de transfert sur le Pi → le serveur (FFT, 48 bandes en échelle logarithmique, un retard pour que les barres tombent avec le son) → des datagrammes UDP vers le lecteur, 25 par seconde. Pour l'activer : `player/spectrum/install.sh` sur le Pi (il sauvegarde `mpd.conf`, ne redémarre MPD que si rien ne joue, et `rollback.sh` défait tout), puis un fichier vide `spectrum.on` dans le dossier de données du serveur et `sh omenu.sh spectrum on` sur le lecteur. `spectrum.conf` dans le dossier de données règle `delay=` (secondes, 0.3 est un bon départ), `dsd=64` (analyse aussi les fichiers DSD64 simples, `.dsf` et `.dff`) et `dsd_gain=` (dB, relève les niveaux DSD, qui sortent plus bas). Il existe pour ce que MPD joue par le Pi : pas pour AirPlay, Roon, Spotify ou Tidal Connect vers le DAC, ni pour les images SACD et le DSD128 et plus, où la page le dit dans une phrase au lieu de dessiner des barres. Voir [docs/spectrum-install.md](docs/spectrum-install.md), [docs/spectrum-protocol.md](docs/spectrum-protocol.md) et [docs/spectrum-study.md](docs/spectrum-study.md).
- **La page lecteur du téléphone, hors de chez soi, comme à la maison** : les commandes sont de nouveau à l'écran (une zone de paroles vide les repoussait dehors), la file d'attente est le bouton à droite du transport et s'ouvre dans une feuille avec *Vider*, les pastilles de format et une pastille *À distance · 4G* sont sous le titre, et le temps restant est affiché. La chaîne du signal tient en quatre boîtes (Source, Serveur, Réseau, Téléphone) avec un badge *Converti* ou *Natif* et un lien *Détails* ; la phrase, le cache, la fréquence de mixage et le débit mesuré sont dans la fenêtre de détails seulement. Un SACD hybride ou un fichier multicanal affiche la stéréo 2.0 que reçoit le téléphone (pas de multicanal hors de chez soi : ni tuile, ni filtre, ni badge, ni liste). Un album a *Aléatoire* et une icône de téléchargement sur chaque piste. Un bandeau hors ligne remplace les compteurs trompeurs.
- **Radio hors de chez soi, comme à la maison** : genres, *Explorer* (par pays, genre et qualité), recherche, un cœur sur la station qui joue. Les stations favorites sont gardées sur le téléphone et fusionnées avec celles de la maison, et rien n'est écrit sur le serveur depuis l'extérieur. L'écoute à distance a pour cela trois nouvelles listes en lecture seule (`GET /r/v1/radio/stations` avec `list=genre`, `explore` et `countries`).
- **Accueil** : un bandeau propose d'activer l'accès à distance quand il est désactivé.
- **Le mini-lecteur du téléphone** : la pochette est un disque qui tourne pendant la lecture et s'arrête en pause.
- L'application Android est inchangée.
- **État honnête** : essayé sur du vrai matériel (un UDP-205, un Raspberry Pi avec MPD, un téléphone) : les aspects plein écran, le spectre avec des fichiers PCM et DSD64, son retard, l'économiseur d'écran (réveillé par une lecture, retenu pendant l'écoute), la page lecteur du téléphone et sa chaîne du signal hors de chez soi, le disque du mini-lecteur. Pas encore essayé : le bandeau hors ligne en mode avion, les genres et *Explorer* de la radio hors de chez soi, l'aléatoire et les téléchargements de la page album hors de chez soi, et le spectre avec des fichiers 5.1. Les barres DSD64 montent moins haut que celles du PCM, même avec `dsd_gain`.
-->

## 1.0.30-beta — 2026-12-06

The Android app now works in the car with Android Auto (your music on the phone, never the OPPO at home), plays albums without gaps, and the library gains smart lists.

**Honest status, what was not tried on real hardware.** This version was tested with the automated tests and on the bench, not yet in real use on every point. Not tried on a real device: Android Auto (in a car or on the Desktop Head Unit), the gapless engine on a phone, smart lists on a phone, opening the app at the edge of the home Wi-Fi or on 4G/mobile data, the title on air of internet radio (ICY) and Listen later. Reopening the OPPO Music page from a phone playback needs player patch 1.5.9, which is a separate release: without it, with the page closed, the player stays on its own USB screen. Expect rough edges and please report them.

- **Android Auto**: OPPO USB Music appears in Android Auto with four tabs. *Home* (Recently played, Listen later and Favourites, as album grids under their titles, 20 albums each), *Downloaded* ("Shuffle all", then the albums on the phone; it works with no network at all), *Library* (Albums A to Z, Artists, Genres) and *Radio stations* ("Endless radio" first, then your favourite stations with the title on air as the subtitle while one plays, and the server's featured lists). An album opens on Play, Shuffle and "Radio from this album", then its tracks. Lists show at most 100 entries; the rest is reached through Artists, Genres and voice search. Playlists are not there yet (the server has none); the household's Smart lists are a folder in the Library tab.
- **Plays without opening the app**: choosing an album, a track or a station in the car starts it on the phone with the same quality rules as in the app (Wi-Fi level or mobile-data level, downloaded files first). The queue, the cover, the title, the artist and the album show on the head unit, with previous/play/next and seeking, plus two extra buttons: a heart for the album (sent to the server like in the app, later when there is no network) and "Radio from this track". The source and quality ("Downloaded · FLAC 16/44.1", "Remote · mobile data · Balanced") are sent with the track; whether the car's screen shows that line depends on the car. For a radio station the title on air is shown.
- **Voice**: "play Miles Davis", "play Kind of Blue", "play FIP". Matching is done on the phone (the server has no search for it), against the library, the downloaded albums and your favourite stations; for an artist a few of their albums are queued. "Play music" with nothing named resumes the queue, else the last album you played, else your downloaded music shuffled.
- **No network, or not set up**: the downloaded albums stay listed and playable offline (Recently played shows the albums played on the phone). With nothing downloaded and the phone not paired (or the server out of reach) the car shows a clear message, in English or French, instead of an empty list.
- **One player**: the car, the notification and the app's screen drive the same playback; changing track in the car is reflected in the app.
- **Requirement, because this app is not installed from the Play Store**: Android Auto only lists apps from the Play Store unless you allow others. On the phone: open Android Auto's settings, tap *Version* about ten times until it says developer mode is on, open the three-dot menu, *Developer settings*, and switch on *Unknown sources*. On recent phones this switch is called *Allow apps from unverified developers* and Google imposes a 24-hour security delay before it can be switched on: start the delay, do not cancel it, and come back the next day. Then tick OPPO USB Music under *Customise launcher*. Then reconnect the phone to the car; the app appears in the apps and media list. (Android Auto's menus change between versions; the Desktop Head Unit from Google's tools uses the same switch.)
- **Gapless playback on the phone**: consecutive tracks of an album (live albums, classical works, continuous mixes) now play with no gap and no click, for streamed and for downloaded tracks, with the screen off, from the app, the notification and the car. The app decodes the tracks itself and feeds one continuous audio output, and the next track is opened in advance. How exact it is depends on the quality level. **Original, CD quality and Hi-Res (FLAC, converted or not, and downloaded FLAC): sample-exact.** **Balanced and Bandwidth saver (Opus): sample-exact** when the track comes from the server's cache, which is the case for the next track as it is prepared ahead; a track the server is still converting while you listen has its last few milliseconds of padding (under 20 ms of silence) left on the end. **MP3 originals**: trimmed using the encoder delay stored in the file (files without it, and all other lossy formats such as AAC/M4A and Ogg Vorbis, WAV, and internet radio, keep the previous playback, which is near-gapless at best). When two tracks differ in sample rate or channels, the audio output is rebuilt while the previous track finishes, so the pause is a few milliseconds. If the new decoder fails on a track or the phone cannot decode its format, that track plays with the previous player, and the reason goes into the diagnostic. Position, seeking, pause, the notification and Android Auto behave as before. On mobile data the next track still follows the server's preparation (a track not ready yet starts when it is, with a short pause, as before). No setting: it is simply on.
- **Smart lists** (Library tab, "Smart lists" pill): saved lists of albums built from rules (genre, artist, year, format, hi-res, channels, DR, date added, last played, play count, favourite, Listen later, downloaded on this phone), match all or any, a sort and a limit. Eight ready-made lists (Never played, Added this month, Hi-Res, Multichannel, Favourites not played for 6 months, Most played, High DR, The 70s) that you can edit or delete. Lists are kept on the home server for the household, evaluated there, and editable at home only. Each list can be kept downloaded on the phone and shown on the home page; the phone's downloaded albums are listed offline; Android Auto has a Smart lists folder. New routes: /api/smart (home) and /r/v1/lists (away).
- **Opening the app on mobile data or at the edge of the home Wi-Fi**: the app no longer sits on a blank screen or the "Something went wrong" page when the server is slow or out of reach. When it does not answer within a few seconds, the kept copy of the app and the downloaded albums are shown, and the app switches to the connected view by itself as soon as the server answers or the network changes. The home and Internet addresses are tried in parallel, the home address is not even tried on mobile data, a network change cuts the attempts bound to the old network, and the problem page's diagnostic now lists each address tried with how long it took.
- **Playing from the phone while the TV is on the player's Home**: the player no longer stays on its own OPPO "USB" screen; it opens the OPPO Music page, as for a playback started from the TV page. With the OPPO Music page closed this needs player patch 1.5.9 (it opens the page by itself, without the SETUP key).
- **The player's own music page** (needs a player patch with this support, where it is off by default): while this server plays to the player's USB DAC, the server can feed the player's own now-playing screen on the TV (cover, title, artist, album, time and progress), from `GET /api/tv/nowplaying`; its keys play/pause, next, previous and seek 10 s back or forward. The cover is a 636 × 636 baseline JPEG. Nothing is shown when another source or output plays.
- **Stays at home on Wi-Fi**: the app now retries the home network with a longer budget and re-checks it while connected to Wi-Fi, so it no longer stays in remote (4G) mode at home. Its diagnostic now says why a home check failed.
- Android app: version 1.0.13-beta (versionCode 17). Only Android Auto, the system's media controls and the Google Assistant may browse the library through this service.
<!-- fr
Application Android : OPPO USB Music fonctionne maintenant dans la voiture avec Android Auto, enchaîne les albums sans coupure, et la bibliothèque gagne les listes intelligentes. Dans la voiture : votre musique sur le téléphone, jamais l'OPPO de la maison.

**État honnête, ce qui n'a pas été essayé en vrai.** Cette version a été vérifiée par les tests automatiques et sur banc, pas encore à l'usage sur tous les points. Pas essayés sur un vrai appareil : Android Auto (dans une voiture ou sur le Desktop Head Unit), le moteur sans coupure sur un téléphone, les listes intelligentes sur un téléphone, l'ouverture de l'application en bordure du Wi-Fi de la maison ou en 4G/données mobiles, le titre en cours des radios internet (ICY) et À écouter plus tard. La réouverture de la page OPPO Music depuis une lecture du téléphone demande le patch lecteur 1.5.9, qui est une publication séparée : sans lui, page fermée, le lecteur reste sur son écran USB. Attendez-vous à des défauts et signalez-les.

- **Android Auto** : OPPO USB Music apparaît dans Android Auto avec quatre onglets. *Accueil* (Écoutés récemment, À écouter plus tard et Favoris, en grilles d'albums sous leur titre, 20 albums chacun), *Téléchargés* (« Tout lire en aléatoire », puis les albums du téléphone ; ils marchent sans aucun réseau), *Bibliothèque* (Albums de A à Z, Artistes, Genres) et *Stations de radio* (« Radio infinie » d'abord, puis vos stations favorites avec le titre en cours en sous-titre pendant l'écoute, et les listes à la une du serveur). Un album s'ouvre sur Lire, Aléatoire et « Radio de cet album », puis ses titres. Les listes montrent au plus 100 entrées ; le reste s'atteint par Artistes, Genres et la recherche vocale. Les listes de lecture ne sont pas encore là (le serveur n'en a pas) ; les listes intelligentes du foyer sont un dossier de l'onglet Bibliothèque.
- **Lecture sans ouvrir l'application** : choisir un album, un titre ou une station dans la voiture la lance sur le téléphone avec les mêmes règles de qualité que dans l'application (niveau Wi-Fi ou données mobiles, fichiers téléchargés d'abord). La file, la pochette, le titre, l'artiste et l'album s'affichent sur l'autoradio, avec précédent/lecture/suivant et déplacement dans le titre, plus deux boutons : un cœur pour l'album (envoyé au serveur comme dans l'application, plus tard sans réseau) et « Radio de ce titre ». La source et la qualité (« Téléchargé · FLAC 16/44.1 », « À distance · données mobiles · Équilibré ») accompagnent le titre ; son affichage dépend de la voiture. Pour une station, le titre en cours est affiché.
- **Voix** : « joue Miles Davis », « joue Kind of Blue », « joue FIP ». La recherche se fait sur le téléphone (le serveur n'a pas de recherche pour cela), dans la bibliothèque, les albums téléchargés et vos stations favorites ; pour un artiste, quelques-uns de ses albums sont mis en file. « Joue de la musique » sans rien préciser reprend la file, sinon le dernier album écouté, sinon vos titres téléchargés en aléatoire.
- **Sans réseau, ou pas configuré** : les albums téléchargés restent listés et jouables hors ligne (Écoutés récemment montre les albums joués sur le téléphone). Sans rien de téléchargé et avec un téléphone non appairé (ou un serveur injoignable), la voiture affiche un message clair, en français ou en anglais, au lieu d'une liste vide.
- **Un seul lecteur** : la voiture, la notification et l'écran de l'application pilotent la même lecture ; changer de titre dans la voiture se voit dans l'application.
- **Prérequis, car cette application ne vient pas du Play Store** : Android Auto ne liste que les applications du Play Store sauf si vous en autorisez d'autres. Sur le téléphone : ouvrez les réglages d'Android Auto, touchez *Version* une dizaine de fois jusqu'à l'activation du mode développeur, ouvrez le menu à trois points, *Paramètres pour les développeurs*, et activez *Sources inconnues*. Sur les téléphones récents, cet interrupteur s'appelle *Autoriser les applis de développeurs non validés* et Google impose un délai de sécurité de 24 heures avant de pouvoir l'activer : lancez le délai, ne l'annulez pas, et revenez le lendemain. Cochez ensuite OPPO USB Music dans *Personnaliser le lanceur*. Reconnectez ensuite le téléphone à la voiture ; l'application apparaît dans la liste des applications et des médias. (Les menus d'Android Auto changent selon les versions ; le Desktop Head Unit des outils de Google utilise le même réglage.)
- **Lecture sans coupure sur le téléphone** : les titres qui s'enchaînent dans un album (disques en concert, œuvres classiques, mix continus) se jouent maintenant sans trou ni clic, en flux comme téléchargés, écran éteint, depuis l'application, la notification et la voiture. L'application décode elle-même les titres et alimente une seule sortie audio continue ; le titre suivant est ouvert à l'avance. La précision dépend du niveau de qualité. **Original, qualité CD et Hi-Res (FLAC, converti ou non, et FLAC téléchargé) : exacte à l'échantillon près.** **Équilibré et Économie de débit (Opus) : exacte à l'échantillon près** quand le titre vient du cache du serveur, ce qui est le cas du titre suivant puisqu'il est préparé à l'avance ; un titre que le serveur est encore en train de convertir pendant l'écoute garde à la fin quelques millisecondes de remplissage (moins de 20 ms de silence). **MP3 d'origine** : coupé d'après le retard d'encodeur inscrit dans le fichier (les fichiers sans cette information et les autres formats avec perte comme AAC/M4A et Ogg Vorbis, le WAV et les radios internet gardent la lecture précédente, au mieux presque sans coupure). Quand deux titres n'ont pas la même fréquence d'échantillonnage ou le même nombre de canaux, la sortie audio est reconstruite pendant que le titre précédent se termine : la pause est de quelques millisecondes. Si le nouveau décodeur échoue sur un titre ou que le téléphone ne sait pas décoder son format, ce titre est joué par l'ancien lecteur et la raison est notée dans le diagnostic. Position, déplacement dans le titre, pause, notification et Android Auto se comportent comme avant. En données mobiles, le titre suivant suit toujours la préparation du serveur (un titre pas encore prêt démarre quand il l'est, avec une courte pause, comme avant). Aucun réglage : c'est simplement actif.
- **Listes intelligentes** (onglet Bibliothèque, pastille « Listes intelligentes ») : des listes d'albums enregistrées, construites à partir de règles (genre, artiste, année, format, Hi-Res, canaux, DR, date d'ajout, dernière écoute, nombre d'écoutes, favori, À écouter plus tard, téléchargé sur ce téléphone), toutes les règles ou au moins une, un tri et une limite. Huit listes toutes faites (Jamais écoutés, Ajoutés ce mois-ci, Hi-Res, Multicanal, Favoris pas écoutés depuis 6 mois, Les plus écoutés, DR élevé, Années 70), modifiables et supprimables. Les listes sont gardées sur le serveur de la maison pour tout le foyer, calculées là, et modifiables à la maison seulement. Chaque liste peut être gardée téléchargée sur le téléphone et affichée sur l'accueil ; hors ligne, on voit ses albums téléchargés ; Android Auto a un dossier Listes intelligentes. Nouvelles routes : /api/smart (maison) et /r/v1/lists (à distance).
- **Ouverture de l'application en données mobiles ou en bordure du Wi-Fi de la maison** : l'application ne reste plus sur un écran vide ni sur la page « Un problème est survenu » quand le serveur est lent ou injoignable. S'il ne répond pas en quelques secondes, la copie gardée de l'application et les albums téléchargés s'affichent, puis l'application passe seule à la vue connectée dès que le serveur répond ou que le réseau change. Les adresses de la maison et d'Internet sont essayées en parallèle, l'adresse de la maison n'est même pas essayée en données mobiles, un changement de réseau coupe les tentatives liées à l'ancien réseau, et le diagnostic de la page de problème indique chaque adresse essayée avec sa durée.
- **Lecture lancée depuis le téléphone pendant que la TV est sur l'accueil du lecteur** : le lecteur ne reste plus sur son écran « USB » d'origine ; il ouvre la page OPPO Music, comme pour une lecture lancée depuis la page de la TV. Avec la page OPPO Music fermée, cela demande le patch lecteur 1.5.9 (le lecteur la rouvre de lui-même, sans la touche SETUP).
- **La page musique du lecteur** (demande un patch du lecteur qui la gère, désactivée par défaut) : tant que ce serveur joue vers le DAC USB du lecteur, il peut alimenter l'écran « en cours de lecture » du lecteur lui-même sur la télé (pochette, titre, artiste, album, temps et progression), par `GET /api/tv/nowplaying` ; ses touches font lecture/pause, suivant, précédent et saut de 10 s en arrière ou en avant. La pochette est un JPEG de base de 636 × 636. Rien ne s'affiche quand une autre source ou une autre sortie joue.
- **Reste à la maison en Wi-Fi** : l'application réessaie le réseau local avec un délai plus long et le revérifie tant qu'elle est en Wi-Fi, pour ne plus rester en mode distant (4G) à la maison. Son diagnostic dit maintenant pourquoi un test a échoué.
- Application Android : version 1.0.13-beta (versionCode 17). Seuls Android Auto, les commandes multimédia du système et l'Assistant Google peuvent parcourir la bibliothèque par ce service.
-->

## 1.0.29-beta — 2026-12-05

The phone's screens now follow the approved design. Settings away from home (and the new "This phone" block in the app at home) are cards of rows, quality levels are picked in a bottom sheet, and the Downloaded tab no longer overlaps on a narrow phone.

- **Settings › This phone**: *Playback* (choose the best quality automatically; the level on Wi-Fi and on mobile data, dimmed while automatic, picked from a bottom sheet instead of a drop-down), *Downloads* (Wi-Fi only, download quality, smart downloads, storage used and allowed; the downloads screen of the app stays for the list, the storage limit and the smart downloads' details), *Remote access* (paired with your server, Unpair) and a collapsed *Advanced* section (server address, connection, app and server versions, diagnostic with Copy and Send, language). At home in the app the same block comes first, then the server's settings as before. A browser sees no change.
- **Home away from home**: a "Listening on this phone" card shows the state and the quality level in use, with a "Quality" link to the settings.
- **Now playing away from home**: tap the signal path for the full chain: source format, what the server did to it (nothing, or each conversion), the network (level, format, Wi-Fi or mobile data, measured speed) and the phone's output.
- **Album page**: below the buttons, the size of the album at the download quality before you download ("CD quality · about 410 MB"), then the progress in megabytes with a bar, then "Downloaded · available offline" with its size.
- **Fixes**: on a narrow phone the "Downloaded" title and the "Manage downloads" button no longer overlap (the button goes under the title). An album kept on the phone that the server's library does not list is still shown in Downloaded (the app supplies its tags), the tab never says "Nothing downloaded" when something is held, and it redraws when a download finishes or is removed.
- **Listen later**: mark an album from its page or its menu (clock button), at home and away from home. The list is kept on the server, one for the whole household, and a "Listen later" row appears on the home page under "Recently played" (newest first, hidden while empty). An album leaves the list once you start playing it at home, or once a track of it has finished on a phone. In the app, *Settings › This phone › Home* has a switch to hide the row on that phone. Choices made without a network are sent later, like hearts.
- **Radio, title on air**: stations that announce what they are playing (ICY metadata) now show the title on the now-playing screen and the mini player, with the station name under it. At home on the USB player this was already so. Away from home the server reads the title from the relay it already runs for the phone and passes it over a small endpoint (`/r/v1/radio/title`); when the phone plays a station straight from the station, the app itself takes a short look at the stream every 20 seconds (a few KB) while it plays. Nothing runs when nobody listens, and a station that sends no title plays exactly as before. The lock-screen notification shows the title too.
- **Settings by sections**: Settings is now a list of sections (This phone in the app, then Players and output, Sound, Library, Services, Radio, Remote access, General), each with a live one-line summary ("2,138 albums · 3 folders", "Tidal connected · Roon connected", "Reachable from the Internet · 1 phone paired"…) and a badge when something needs attention (an update, remote access not reachable, the player patch not running). A section opens on its own page (`#/settings/<id>`, with Back); on a wide screen the list is on the left and the section on the right. Away from home the server's sections are grey ("Available at home"). Nothing was removed: every setting moved into the section it belongs to (the language is now under General, the remote-access options under Advanced). While the first-time setup is not finished, a "Finish the installation" row (with the step) sits at the top.
- **Home and USB player**: on a phone the Albums / Artists / Composers tiles fit the width, three per row, with no sideways scrolling. In Settings › Players and output, what the USB player accepts (AirPlay, Spotify Connect, UPnP/DLNA, Roon) and its name are shown directly instead of folded away; "Apply" appears once something is changed.
- Android app: version 1.0.9-beta (versionCode 13): new `later`, `laterPending`, `homeLater` and `setHomeLater` bridge methods (an older app simply has no clock button away from home), and the title on air of the stations the phone plays (the page reads it from the player's state; an older app just shows the station name). The page still works with app 1.0.8 and earlier.
<!-- fr
Les écrans du téléphone suivent maintenant la maquette approuvée. Les réglages hors de chez vous (et le nouveau bloc « Ce téléphone » dans l'application, à la maison) sont des cartes de lignes, les niveaux de qualité se choisissent dans une feuille en bas d'écran, et l'onglet Téléchargés ne se chevauche plus sur un téléphone étroit.

- **Réglages › Ce téléphone** : *Lecture* (choisir automatiquement la meilleure qualité ; le niveau en Wi-Fi et en données mobiles, grisés tant que c'est automatique, choisis dans une feuille plutôt qu'une liste déroulante), *Téléchargements* (Wi-Fi uniquement, qualité des téléchargements, téléchargements intelligents, stockage utilisé et autorisé ; l'écran des téléchargements de l'application reste pour la liste, la limite de stockage et le détail des téléchargements intelligents), *Accès à distance* (appairé avec votre serveur, Désappairer) et une section *Avancé* repliée (adresse du serveur, connexion, versions de l'application et du serveur, diagnostic avec Copier et Envoyer, langue). À la maison, dans l'application, le même bloc vient en premier, puis les réglages du serveur comme avant. Un navigateur ne voit aucun changement.
- **Accueil hors de chez vous** : une carte « Écoute sur ce téléphone » montre l'état et le niveau de qualité utilisé, avec un lien « Qualité » vers les réglages.
- **En cours hors de chez vous** : touchez le chemin du signal pour la chaîne complète : format de la source, ce que le serveur en a fait (rien, ou chaque conversion), le réseau (niveau, format, Wi-Fi ou données mobiles, débit mesuré) et la sortie du téléphone.
- **Page d'un album** : sous les boutons, la taille de l'album à la qualité de téléchargement avant de télécharger (« Qualité CD · environ 410 Mo »), puis la progression en mégaoctets avec une barre, puis « Téléchargé · disponible hors ligne » avec sa taille.
- **Corrections** : sur un téléphone étroit, le titre « Téléchargés » et le bouton « Gérer les téléchargements » ne se chevauchent plus (le bouton passe sous le titre). Un album gardé sur le téléphone que la bibliothèque du serveur ne liste pas apparaît quand même dans Téléchargés (l'application fournit ses étiquettes), l'onglet ne dit jamais « Rien de téléchargé » quand quelque chose est gardé, et il se redessine quand un téléchargement se termine ou est supprimé.
- **À écouter plus tard** : marquez un album depuis sa page ou son menu (bouton horloge), à la maison comme à distance. La liste est gardée sur le serveur, une seule pour toute la maison, et une rangée « À écouter plus tard » apparaît sur l'accueil sous « Écoutés récemment » (les plus récents d'abord, masquée tant qu'elle est vide). Un album quitte la liste dès que vous le lancez à la maison, ou dès qu'un de ses titres a fini d'être joué sur un téléphone. Dans l'application, *Réglages › Ce téléphone › Accueil* a un interrupteur pour masquer la rangée sur ce téléphone. Les choix faits sans réseau sont envoyés plus tard, comme les cœurs.
- **Radio, titre en cours** : les stations qui annoncent ce qu'elles diffusent (métadonnées ICY) affichent maintenant le titre sur l'écran En cours et le mini-lecteur, avec le nom de la station dessous. À la maison, sur le lecteur USB, c'était déjà le cas. Hors de chez vous, le serveur lit le titre dans le relais qu'il fait déjà pour le téléphone et le transmet par un petit point d'accès (`/r/v1/radio/title`) ; quand le téléphone lit une station directement, l'application jette elle-même un bref coup d'œil au flux toutes les 20 secondes (quelques Ko) pendant la lecture. Rien ne tourne quand personne n'écoute, et une station qui n'envoie pas de titre joue exactement comme avant. La notification de l'écran verrouillé affiche aussi le titre.
- **Réglages par rubriques** : les réglages sont maintenant une liste de rubriques (Ce téléphone dans l'application, puis Lecteurs et sortie, Son, Bibliothèque, Services, Radio, Accès à distance, Général), chacune avec un résumé en direct (« 2 138 albums · 3 dossiers », « Tidal connecté · Roon connecté », « Joignable depuis Internet · 1 téléphone appairé »…) et une pastille quand quelque chose demande de l'attention (une mise à jour, l'accès à distance non joignable, le patch du lecteur qui ne tourne pas). Une rubrique s'ouvre sur sa propre page (`#/settings/<id>`, avec Retour) ; sur un grand écran la liste est à gauche et la rubrique à droite. Hors de chez vous, les rubriques du serveur sont grisées (« Disponible à la maison »). Rien n'a été retiré : chaque réglage a rejoint sa rubrique (la langue est sous Général, les options de l'accès à distance sous Avancé). Tant que la première installation n'est pas terminée, une ligne « Terminer l'installation » (avec l'étape) est en haut.
- **Accueil et lecteur USB** : sur un téléphone, les briques Albums / Artistes / Compositeurs tiennent dans la largeur, trois par rangée, sans défilement horizontal. Dans Réglages › Lecteurs et sortie, ce que le lecteur USB accepte (AirPlay, Spotify Connect, UPnP/DLNA, Roon) et son nom sont affichés directement au lieu d'être repliés ; « Appliquer » apparaît dès qu'un réglage change.
- Application Android : version 1.0.9-beta (versionCode 13) : nouvelles méthodes `later`, `laterPending`, `homeLater` et `setHomeLater` du pont (une ancienne application n'a simplement pas le bouton horloge à distance), et le titre en cours des stations que le téléphone lit (la page le lit dans l'état du lecteur ; une ancienne application affiche simplement le nom de la station). La page fonctionne toujours avec l'application 1.0.8 et les précédentes.
-->

## 1.0.28-beta — 2026-12-05

Remote access, part 2: listen offline and keep going away from home. The Android app keeps albums and tracks on the phone, plays the radio (endless, offline and internet stations), looks up lyrics and album information through the server, and never leaves a blank screen.

- **Downloads and smart downloads**: a download button on every album and an item in the track and album menus. The app downloads with its own downloader (mutual TLS, no system download manager): the server prepares the file, the phone fetches it with a resumable Range request, checks its SHA-256 and only then puts it in place; an interrupted download resumes where it stopped, a damaged file is refused. Downloaded tracks play with no server and ignore the playback quality settings. Download quality is separate from playback quality: CD quality by default (FLAC 16-bit; SACD hybrids use their stereo area converted to FLAC), or Original, Balanced, Bandwidth saver, Hi-Res up to 96 kHz. A storage limit (8 GB by default, or a quarter of the free space when that is less), Wi-Fi only by default, per-album removal, "remove smart downloads" and "remove everything". Once a day, on Wi-Fi, while charging and idle by default, the app asks the server (`GET /r/v1/smart`) for your favourites, what you played in the last 30 days and a few discoveries (albums added in the last 60 days and never played, and albums of artists like your favourites'; at most 20 % of the budget), fetches what is missing within the budget and removes the smart albums that left the list, oldest first. Downloads you chose yourself are never touched, an album played this week is never removed, "Keep" turns a smart download into your own, and "Run smart downloads now" is in the downloads screen. `GET /r/v1/smart` answers within a few seconds on a busy server (sizes from memory and durations while a scan runs, exact sizes kept ten minutes).
- **Offline**: with no server, the page shows the downloaded albums (and dims the rest of the library), the unreachable page offers the downloads screen, and the radio goes on with downloaded tracks (the seed's artist first). Downloaded is easy to find: a "Downloaded" tab in the navigation, a "Downloaded" shelf on the home page, a "Downloaded only" filter for albums and tracks, and a badge on album tiles (whole or partial) and track rows.
- **Menus, queue and Now playing away from home**: long press or "…" on an album, a track or the playing track gives Play, Play next, Add to the queue, Favourite, Start radio, Go to the album or the artist, Download or Remove download (never what needs the home system). The phone has its own queue, with a view to reorder, remove or jump, shuffle of what comes next and repeat (off, all, one). The Now playing screen gets a heart, lyrics, "Track 3/12" with the disc and the album's track list; the cover stays when the lyrics are shown, every box of the signal path has its label and the chain wraps cleanly; the home card follows what the phone plays. Tracks the server cannot stream are greyed in search and in Tracks; "Play" (not "Play disc 1") on a multi-disc album; no Retry or Edit away from home; the language choice and the app and server versions are in the phone's settings.
- **Lyrics, album information and artist biography looked up by the server**: no more "open it once at home". The server runs the same lookups as the home page (LRCLIB, MusicBrainz...) for the phone, one at a time from a small queue, with a token bucket per phone and one for the whole port; the page asks again every few seconds while it runs.
- **Remote radio**: *Endless radio*: "Radio from this album / artist / track" asks the server for library tracks like the seed's artist (`GET /r/v1/radio/next`, the same selection as the Pi's endless play, library only: never Tidal) and asks again whenever fewer than three tracks remain; what plays goes to the listening history. *Internet radio*: the Radio tab lists the favourites and Radio Browser stations (read-only: `GET /r/v1/radio/stations`, logos through `/r/v1/radio/logo/<id>`), never played on the OPPO or the Pi, never edited from the remote port. The phone plays MP3, AAC, HLS and Vorbis stations directly and uses the server relay (`GET /r/v1/radio/stream/<station>?q=`) for FLAC and FLAC in Ogg, or after two failed direct attempts. The relay is one live stream per phone: Balanced is MP3 320 kbit/s and Bandwidth saver MP3 128 kbit/s (AAC-LC 256k / 128k in ADTS when ffmpeg has no libmp3lame); the lossless levels are FLAC, then WAV (`live=wav`, 16 or 24-bit PCM with a live header), then MP3 320 (`live=lossy`; `live=opus` is its older name) when the phone's player gives no sound in 8 s, and the phone remembers what did not work. The platform player plays no live Ogg, so the relay never uses Opus. The player gets the relay through a loopback HTTP stream on 127.0.0.1 (random port, one-time path); a live station hides the queue, seek bar and lyrics, shows "Live" and its signal path (the format really delivered, with a note when a fallback happened). A station that refuses (too many listeners, 403 / 429 / 503 or no connection) is tried on its alternate addresses first: a station may have `mirrors` (also allowed in `radio-extra.json`) and Radio Paradise's `stream-uk1`, `stream-dc1`, `stream-tx1`, `stream-tx3` come by rule; only after every address refused is the refusal answered at once (`station_refused`, `Retry-After: 10`) and remembered for 10 s, by any phone, with one upstream connection per phone at most; a lossy twin of the station is mentioned, never switched to. At home the same mirrors are used: starting a station probes quickly (3 s of real time in all, a slow name lookup cannot hold the start) and hands MPD the first address that answers, the main one when none does or the probe fails. The log says which address served each relay. `hello` advertises `features.radio`, `features.radioRelay`, `features.radioRelayFormats` and the capabilities `libmp3lame` and `aac`.
- **Paired phones list, revoked and not-paired screens**: pairing date, last seen, last address, a "this phone" mark, the revoke confirmation names the pairing date; revokes and renames are logged. A revoked phone at home falls back to the home page with "This phone is no longer allowed by the server" and a "Pair again" button; a phone that was never paired and finds no server says "Not paired yet: connect to your home Wi-Fi to pair this phone".
- **Never a blank screen (Android) and diagnostic**: a watchdog shows a native page (reason, "Try again", "Copy diagnostic", the diagnostic itself: mode and why, app version, addresses tried and the last error of each) when nothing has been shown 20 s after a decision or when the start throws; the unreachable, revoked and not-paired pages carry the same diagnostic, which is also sent to the server at the next connection (`POST /r/v1/diag`) or, at home, over `POST /api/phone/diag` on the plain port (local addresses only, 16 KB, 5 an hour per address, logged with every line marked `  | `). A mode check that hangs no longer blocks the next one, and a missing configured address is restored from the pairing.
- **Server endpoints**: `GET /r/v1/download/<album>/<key>?q=` (the complete file from the conversion cache, `X-OUM-SHA256`, 202 + Retry-After until ready, Range and If-Range), `GET /r/v1/size/<album>?q=`, `GET /r/v1/smart?budget=&q=`, an estimate and the source in `prepare`, the signal path as compact JSON in `X-OUM-Source` / `X-OUM-Delivered`, `GET /r/v1/radio/next`, `/r/v1/radio/stations`, `/r/v1/radio/logo/<id>`, `/r/v1/radio/stream/<station>`, `POST /r/v1/diag` and `POST /api/phone/diag`. The track selection moved out of the Pi player into `radio_picks()` (the Pi's behaviour is unchanged, a test guards it).
- **Security hardening**: the radio relay's ffmpeg reads only the piped station (`-protocol_whitelist pipe`) and only the formats a station can be (FLAC, Ogg, MP3, AAC, WAV, Matroska/WebM; no manifest, playlist or concat format), so a hostile station cannot make it fetch addresses itself; every station address and mirror goes through the public-address guard and the exchange with a station that answers oddly (a bad status line, a cut answer) is an ordinary refusal; one relay per phone, start and stop are one atomic step; the plain-port diagnostic is rate-limited, size-limited and marked line by line.
- Android app: version 1.0.7-beta (versionCode 11).
<!-- fr
Accès à distance, deuxième partie : écouter hors connexion et continuer à l'écoute hors de chez vous. L'application Android garde des albums et des pistes sur le téléphone, joue la radio (sans fin, hors connexion et stations Internet), cherche paroles et informations d'album par le serveur, et ne laisse jamais un écran vide.

- **Téléchargements et téléchargements intelligents** : un bouton de téléchargement sur chaque album et un choix dans les menus des pistes et des albums. L'application télécharge avec son propre téléchargeur (TLS mutuel, pas le gestionnaire du système) : le serveur prépare le fichier, le téléphone le récupère par requêtes Range reprenables, vérifie son SHA-256 et ne le range qu'ensuite ; un téléchargement interrompu reprend là où il s'est arrêté, un fichier abîmé est refusé. Les pistes téléchargées se lisent sans serveur et ignorent les réglages de qualité de lecture. La qualité de téléchargement est distincte de celle de lecture : Qualité CD par défaut (FLAC 16 bits ; les SACD hybrides utilisent leur zone stéréo convertie en FLAC), ou Original, Équilibré, Économie de débit, Hi-Res jusqu'à 96 kHz. Une limite de stockage (8 Go par défaut, ou le quart de l'espace libre si c'est moins), Wi-Fi seulement par défaut, suppression par album, « supprimer les téléchargements intelligents » et « tout supprimer ». Une fois par jour, en Wi-Fi, pendant la charge et en veille par défaut, l'application demande au serveur (`GET /r/v1/smart`) vos favoris, ce que vous avez écouté ces 30 derniers jours et quelques découvertes (albums ajoutés depuis 60 jours et jamais écoutés, albums d'artistes proches de vos favoris ; au plus 20 % du budget), récupère ce qui manque dans le budget et supprime les albums intelligents sortis de la liste, du plus ancien au plus récent. Les téléchargements que vous avez choisis ne sont jamais touchés, un album écouté cette semaine n'est jamais supprimé, « Garder » transforme un téléchargement intelligent en téléchargement à vous, et « Lancer les téléchargements intelligents maintenant » est dans l'écran des téléchargements. `GET /r/v1/smart` répond en quelques secondes sur un serveur occupé (tailles tirées de la mémoire et des durées pendant un scan, tailles exactes gardées dix minutes).
- **Hors connexion** : sans serveur, la page montre les albums téléchargés (et grise le reste de la bibliothèque), la page « serveur injoignable » propose l'écran des téléchargements, et la radio continue avec les pistes téléchargées (l'artiste de départ d'abord). Les téléchargés sont faciles à trouver : un onglet « Téléchargés » dans la navigation, une étagère « Téléchargés » sur l'accueil, un filtre « Téléchargés seulement » pour les albums et les pistes, et un badge sur les vignettes d'albums (complet ou partiel) et les lignes de pistes.
- **Menus, file d'attente et lecture en cours hors de chez vous** : appui long ou « … » sur un album, une piste ou la piste en cours donne Lire, Lire ensuite, Ajouter à la file, Favori, Lancer une radio, Aller à l'album ou à l'artiste, Télécharger ou Supprimer le téléchargement (jamais ce qui demande le système de la maison). Le téléphone a sa propre file d'attente, avec une vue pour réordonner, retirer ou sauter, un mélange de la suite et la répétition (non, tout, un titre). L'écran En cours reçoit un cœur, les paroles, « Piste 3/12 » avec le disque et la liste des pistes de l'album ; la pochette reste quand les paroles sont affichées, chaque case du chemin du signal a son étiquette et la chaîne passe à la ligne proprement ; la carte de l'accueil suit ce que le téléphone lit. Les pistes que le serveur ne peut pas diffuser sont grisées dans la recherche et dans Pistes ; « Lire » (et non « Lire le disque 1 ») sur un album à plusieurs disques ; ni Réessayer ni Modifier hors de chez vous ; le choix de la langue et les versions de l'application et du serveur sont dans les réglages du téléphone.
- **Paroles, informations d'album et biographie d'artiste cherchées par le serveur** : fini le « ouvrez-le une fois à la maison ». Le serveur fait pour le téléphone les mêmes recherches que la page d'accueil (LRCLIB, MusicBrainz...), une à la fois depuis une petite file, avec un seau de jetons par téléphone et un pour tout le port ; la page redemande toutes les quelques secondes tant que ça tourne.
- **Radio à distance** : *Radio sans fin* : « Radio à partir de cet album / artiste / titre » demande au serveur des pistes de la bibliothèque proches de l'artiste de départ (`GET /r/v1/radio/next`, la même sélection que la lecture sans fin du Pi, bibliothèque seulement : jamais Tidal) et redemande dès qu'il reste moins de trois pistes ; ce qui est lu va à l'historique. *Radio Internet* : l'onglet Radio liste les favoris et les stations Radio Browser (lecture seule : `GET /r/v1/radio/stations`, logos par `/r/v1/radio/logo/<id>`), jamais lues sur l'OPPO ni le Pi, jamais modifiées depuis le port distant. Le téléphone lit directement les stations MP3, AAC, HLS et Vorbis et passe par le relais du serveur (`GET /r/v1/radio/stream/<station>?q=`) pour le FLAC et le FLAC dans Ogg, ou après deux échecs en direct. Le relais est un flux en direct par téléphone : Équilibré est du MP3 320 kbit/s et Économie de débit du MP3 128 kbit/s (AAC-LC 256k / 128k en ADTS si ffmpeg n'a pas libmp3lame) ; les niveaux sans perte sont en FLAC, puis en WAV (`live=wav`, PCM 16 ou 24 bits avec un en-tête de direct), puis en MP3 320 (`live=lossy` ; `live=opus` est son ancien nom) quand le lecteur du téléphone ne donne pas de son en 8 s, et le téléphone retient ce qui n'a pas marché. Le lecteur du système ne lit pas un Ogg en direct : le relais n'utilise donc jamais Opus. Le lecteur reçoit le relais par un flux HTTP local sur 127.0.0.1 (port aléatoire, chemin à usage unique) ; une station en direct masque la file, la barre de position et les paroles, affiche « En direct » et son chemin du signal (le format réellement livré, avec une note quand un repli a eu lieu). Une station qui refuse (trop d'auditeurs, 403 / 429 / 503 ou pas de connexion) est d'abord essayée sur ses adresses de secours : une station peut avoir des `mirrors` (aussi permis dans `radio-extra.json`) et `stream-uk1`, `stream-dc1`, `stream-tx1`, `stream-tx3` de Radio Paradise viennent par règle ; ce n'est qu'après le refus de toutes les adresses que le refus est répondu aussitôt (`station_refused`, `Retry-After: 10`) et retenu 10 s, pour tous les téléphones, avec une seule connexion amont par téléphone ; une version avec perte de la station est mentionnée, jamais choisie d'office. À la maison, les mêmes miroirs servent : le démarrage d'une station sonde vite (3 s de temps réel en tout, une résolution de nom lente ne retient pas le démarrage) et donne à MPD la première adresse qui répond, l'adresse principale si aucune ne répond ou si la sonde échoue. Le journal dit quelle adresse a servi chaque relais. `hello` annonce `features.radio`, `features.radioRelay`, `features.radioRelayFormats` et les capacités `libmp3lame` et `aac`.
- **Liste des téléphones appairés, écrans révoqué et non appairé** : date d'appairage, dernier passage, dernière adresse, marque « ce téléphone », la confirmation de révocation donne la date d'appairage ; révocations et renommages sont journalisés. Un téléphone révoqué, à la maison, revient sur la page d'accueil avec « Ce téléphone n'est plus autorisé par le serveur » et un bouton « Appairer de nouveau » ; un téléphone jamais appairé qui ne trouve pas de serveur dit « Pas encore appairé : connectez-vous à votre Wi-Fi maison pour appairer ce téléphone ».
- **Jamais d'écran vide (Android) et diagnostic** : un chien de garde affiche une page native (raison, « Réessayer », « Copier le diagnostic », le diagnostic : mode et motif, version, adresses essayées et dernière erreur de chacune) quand rien n'est affiché 20 s après une décision ou que le démarrage échoue ; les pages injoignable, révoqué et non appairé portent le même diagnostic, envoyé aussi au serveur à la prochaine connexion (`POST /r/v1/diag`) ou, à la maison, par `POST /api/phone/diag` sur le port clair (adresses locales seulement, 16 Ko, 5 par heure et par adresse, journalisé avec chaque ligne marquée `  | `). Un contrôle de mode qui reste bloqué ne bloque plus le suivant, et une adresse configurée manquante est rétablie depuis l'appairage.
- **Points d'accès du serveur** : `GET /r/v1/download/<album>/<piste>?q=` (le fichier complet depuis le cache de conversion, `X-OUM-SHA256`, 202 + Retry-After tant qu'il n'est pas prêt, Range et If-Range), `GET /r/v1/size/<album>?q=`, `GET /r/v1/smart?budget=&q=`, une estimation et la source dans `prepare`, la chaîne du signal en JSON compact dans `X-OUM-Source` / `X-OUM-Delivered`, `GET /r/v1/radio/next`, `/r/v1/radio/stations`, `/r/v1/radio/logo/<id>`, `/r/v1/radio/stream/<station>`, `POST /r/v1/diag` et `POST /api/phone/diag`. Le choix des pistes a quitté le lecteur du Pi pour `radio_picks()` (le comportement du Pi est inchangé, un test le garde).
- **Durcissement** : l'ffmpeg du relais radio ne lit que la station qu'on lui envoie (`-protocol_whitelist pipe`) et seulement les formats qu'une station peut être (FLAC, Ogg, MP3, AAC, WAV, Matroska/WebM ; aucun format de manifeste, de liste ou de concaténation), si bien qu'une station hostile ne peut pas lui faire chercher des adresses elle-même ; chaque adresse de station et de miroir passe par le contrôle d'adresse publique et un échange avec une station qui répond de travers (ligne d'état invalide, réponse coupée) est un refus ordinaire ; un relais par téléphone, arrêt et démarrage forment une seule étape atomique ; le diagnostic du port clair est limité en débit et en taille, et marqué ligne à ligne.
- Application Android : version 1.0.7-beta (versionCode 11).
-->

## 1.0.27-beta — 2026-12-05

Remote access: the Android app now browses and plays your library from anywhere, like Roon ARC, with nothing to install on the router or at a third party. Off by default; the Android app is the only client.

- **Turn it on and pair**: Settings › Remote access switches on a second listener (port 8099, `REMOTE_PORT`). At home, on the Wi-Fi, open the page in the Android app and press "Pair this phone": a 5-minute window opens (single-use code exchanged by the app itself) on the pairing port (8100, `REMOTE_PAIR_PORT`), open only during that window and never to be forwarded on the router. Paired phones are listed, renamed or revoked (live connections close at once); up to 10 phones, unused ones expire after 180 days; an optional admin code protects the panel.
- **Reaching your home**: the server opens the remote port on the router by UPnP (else PCP or NAT-PMP) and says what it found: reachable, CGNAT, a second router, or the manual rule "forward TCP port N" with a check that the published port really leads to this server. It only touches its own mapping (a crash is cleaned up at the next start, a permanent one included). Optional IPv6 firewall pinhole (closed again when switched off). With a fixed address, a public name (any DDNS name) is the address phones try; or this server keeps a DuckDNS name up to date itself (name and token in the panel, one request to duckdns.org when the address changes). The app tries the home address first, then IPv6 and the public address, and keeps the one that answers.
- **Playback levels (as in Roon ARC)**: Original, CD quality (FLAC 16-bit), Balanced (Opus 320 kbit/s), Bandwidth saver (Opus 96 kbit/s) and the optional Hi-Res up to 96 kHz, chosen separately for Wi-Fi and mobile data, with an Automatic mode that steps down when the network cannot keep up and back up after three good tracks (it ignores the slowness of a SACD conversion still being made, resets when the network type changes, and counts lossy files at their own bitrate). The next track is prepared in advance; a prefetch never delays a skip (one at a time per phone, and a track you play takes its place). Conversions are kept in `remote/cache` (5 GB, `REMOTE_CACHE_MB`). The player shows the signal path from source to phone.
- **SACD**: the stereo area of a disc image streams whenever the disc has one (else the multichannel area folded to stereo), DSD and DST, as 24-bit FLAC at 88.2 kHz or lower levels. Memory: a DST conversion decodes in segments and keeps up to about 17 MB per decoded 2-second segment in flight (six channels) plus small files in `/dev/shm` (falling back to the data folder when it is full); at most 2 DST conversions run at once for all phones (`REMOTE_DST_MAX`, default 2) and 3 segment decoders each (`REMOTE_DST_THREADS`), so the default stays under about 200 MB.
- **Favourites and library sections**: the heart on an album works from the phone; two more Library tabs, Folders and Playlists (Listen Later comes later), at home and away. Folders shows the albums' own folder paths (relative to the music folder, no absolute path) to paired phones.
- **Diagnostics**: the app can send an error log (and reports a crash at its next start); the server keeps the 100 most recent files in `remote/diag/` and writes them to its log with every line marked `  | `, so they cannot pass for log lines of the server. "This phone" shows the mode, the addresses tried and the last error of each.
- **Security**: phones and server authenticate each other with keys (mutual TLS 1.2+); the phone's key never leaves its Keystore and the phone pins the server's key. Only a short list of exact paths exists on the remote port (the read-only library, covers, streams, and a few small writes: favourites, the played log, diagnostics): the player, Tidal, the OPPO, Denon, settings and everything that changes the system stay on port 8098. Each phone has request, connection and rate limits; a revoked phone is cut at once.
- Docker (bridge) and Unraid: publish ports 8099 (and 8100 for pairing, on the home network only); the Unraid template and the Synology package now declare them.
- Android app: version 1.0.3-beta (its own numbering, versionCode 5) with remote mode; the package id and the signing key are unchanged.
<!-- fr
Accès à distance : l'application Android parcourt et lit maintenant votre bibliothèque de n'importe où, comme Roon ARC, sans rien installer sur la box ni chez un tiers. Désactivé par défaut ; l'application Android est le seul client.

- **Activer et appairer** : Réglages › Accès à distance active un second écouteur (port 8099, `REMOTE_PORT`). À la maison, sur le Wi-Fi, ouvrez la page dans l'application Android et appuyez sur « Appairer ce téléphone » : une fenêtre de 5 minutes s'ouvre (code à usage unique échangé par l'application elle-même) sur le port d'appairage (8100, `REMOTE_PAIR_PORT`), ouvert seulement pendant cette fenêtre et à ne jamais rediriger sur la box. Les téléphones appairés sont listés, renommés ou révoqués (les connexions en cours se ferment aussitôt) ; 10 téléphones au plus, ceux inutilisés expirent après 180 jours ; un code administrateur facultatif protège le panneau.
- **Joindre votre domicile** : le serveur ouvre le port distant sur la box par UPnP (sinon PCP ou NAT-PMP) et dit ce qu'il a trouvé : joignable, CGNAT, deuxième routeur, ou la règle manuelle « rediriger le port TCP N » avec vérification que le port publié mène bien à ce serveur. Il ne touche qu'à sa propre redirection (un plantage est nettoyé au démarrage suivant, redirection permanente comprise). Trou de pare-feu IPv6 facultatif (refermé quand on le désactive). Avec une adresse fixe, un nom public (n'importe quel nom DDNS) est l'adresse essayée par les téléphones ; ou ce serveur tient lui-même à jour un nom DuckDNS (nom et jeton dans le panneau, une requête à duckdns.org quand l'adresse change). L'application essaie d'abord l'adresse de la maison, puis l'IPv6 et l'adresse publique, et garde celle qui répond.
- **Niveaux de lecture (comme Roon ARC)** : Original, Qualité CD (FLAC 16 bits), Équilibré (Opus 320 kbit/s), Économie de débit (Opus 96 kbit/s) et Hi-Res jusqu'à 96 kHz en option, choisis séparément pour le Wi-Fi et les données mobiles, avec un mode Automatique qui descend quand le réseau ne suit pas et remonte après trois bonnes pistes (il ignore la lenteur d'une conversion SACD encore en cours, repart de zéro quand le type de réseau change et compte les fichiers avec perte à leur propre débit). La piste suivante est préparée à l'avance ; un préchargement ne retarde jamais un saut (un à la fois par téléphone, et une piste que vous lancez prend sa place). Les conversions sont gardées dans `remote/cache` (5 Go, `REMOTE_CACHE_MB`). Le lecteur montre le chemin du signal de la source au téléphone.
- **SACD** : la zone stéréo d'une image de disque est lue dès que le disque en a une (sinon la zone multicanal mixée en stéréo), DSD et DST, en FLAC 24 bits à 88,2 kHz ou en niveaux plus bas. Mémoire : une conversion DST décode par segments et garde jusqu'à environ 17 Mo par segment décodé de 2 secondes (six canaux) en vol, plus de petits fichiers dans `/dev/shm` (repli sur le dossier de données s'il est plein) ; au plus 2 conversions DST à la fois pour tous les téléphones (`REMOTE_DST_MAX`, 2 par défaut) et 3 décodeurs de segments chacune (`REMOTE_DST_THREADS`), donc la mémoire reste sous 200 Mo environ par défaut.
- **Favoris et sections de la bibliothèque** : le cœur sur un album fonctionne depuis le téléphone ; deux onglets de plus, Dossiers et Listes de lecture (Écouter plus tard viendra plus tard), à la maison comme à distance. Dossiers montre aux téléphones appairés les chemins des dossiers des albums (relatifs au dossier de musique, aucun chemin absolu).
- **Diagnostic** : l'application peut envoyer un journal d'erreurs (et signale un plantage à son démarrage suivant) ; le serveur garde les 100 fichiers les plus récents dans `remote/diag/` et les écrit dans son journal avec chaque ligne marquée `  | `, pour qu'ils ne passent pas pour des lignes du serveur. « Ce téléphone » montre le mode, les adresses essayées et la dernière erreur de chacune.
- **Sécurité** : téléphones et serveur s'authentifient mutuellement par des clés (TLS mutuel 1.2+) ; la clé du téléphone ne quitte jamais son Keystore et le téléphone épingle la clé du serveur. Seule une courte liste de chemins exacts existe sur le port distant (la bibliothèque en lecture seule, les pochettes, les flux, et quelques petites écritures : favoris, historique d'écoute, diagnostic) : le lecteur, Tidal, l'OPPO, le Denon, les réglages et tout ce qui modifie le système restent sur le port 8098. Chaque téléphone a des limites de requêtes, de connexions et de débit ; un téléphone révoqué est coupé aussitôt.
- Docker (bridge) et Unraid : publiez les ports 8099 (et 8100 pour l'appairage, sur le réseau de la maison seulement) ; le modèle Unraid et le paquet Synology les déclarent maintenant.
- Application Android : version 1.0.3-beta (sa propre numérotation, versionCode 5) avec le mode distant ; l'identifiant du paquet et la clé de signature ne changent pas.
-->

## 1.0.26-beta — 2026-12-04

- Roon: the full-screen player shows the cover (only the mini player did); the signal chain's DAC column tells the number of channels (DAC ES9038 · 7.1 ch), and with Roon the source column reads "Roon" (its API gives the stream, not the file)
- The USB player's agent and the Android app are unchanged
<!-- fr
- Roon : le lecteur plein écran affiche la pochette (seul le mini-lecteur le faisait) ; la colonne DAC de la chaîne du signal indique le nombre de canaux (DAC ES9038 · 7.1 ch), et avec Roon la colonne source indique « Roon » (son API donne le flux, pas le fichier)
- L'agent du lecteur USB et l'application Android ne changent pas
-->

## 1.0.25-beta — 2026-12-04

- Roon extension (Settings › Roon, off by default): OPPO USB Music connects to the Roon Core as an extension (the community `roonapi` 0.1.6, Apache-2.0, installed once into the data folder; authorise it in Roon › Settings › Extensions). While Roon plays on the USB player, the now playing page, the mini player, the Android notification and the player's TV page show Roon's title, artist, album, cover and position, the source reads "From Roon" (it said "From a phone"), and the transport buttons, the seek bar and the TV remote's play/pause, previous, next and stop keys drive Roon. The Core is discovered on the network or its address is typed (needed from a container); the zone is the "OPPO UDP-205 USB DAC 7.1" output unless chosen. Roon not installed or the Core off: a status line explains, retried with a growing pause. Roon's API gives no file format: the chain's source column still shows the stream the player sends
- The signal chain's OPPO column and verdict now read the receiver while a renderer (Roon, AirPlay, Spotify, Tidal Connect) plays: they stayed "not read yet" / "Starting"
- The Denon input follows what a renderer plays, as for the library's own playback: the multichannel input for more than two channels (Roon's 5.1 padded to 8 included), the stereo input for two, chosen when the session starts and when the channel count changes
- The USB player's agent and the Android app are unchanged
<!-- fr
- Extension Roon (Réglages › Roon, désactivée par défaut) : OPPO USB Music se connecte au Core Roon comme une extension (la bibliothèque communautaire `roonapi` 0.1.6, Apache-2.0, installée une fois dans le dossier de données ; l'autoriser dans Roon › Réglages › Extensions). Quand Roon joue sur le lecteur USB, la page En cours, le mini-lecteur, la notification Android et la page TV de l'OPPO montrent le titre, l'artiste, l'album, la pochette et la position de Roon, la source indique « Depuis Roon » (c'était « Depuis un téléphone »), et les boutons, la barre de position et les touches lecture/pause, précédent, suivant et stop de la télécommande TV pilotent Roon. Le Core est découvert sur le réseau ou son adresse saisie (nécessaire depuis un conteneur) ; la zone est la sortie « OPPO UDP-205 USB DAC 7.1 » sauf choix contraire. Roon absent ou Core éteint : une ligne d'état l'explique, nouvel essai avec une pause croissante. L'API de Roon ne donne pas le format du fichier : la colonne source de la chaîne montre toujours le flux envoyé par le lecteur
- La colonne OPPO de la chaîne du signal et son verdict lisent maintenant le récepteur pendant qu'un moteur (Roon, AirPlay, Spotify, Tidal Connect) joue : ils restaient « pas encore lu » / « Démarrage »
- L'entrée du Denon suit ce que joue un moteur, comme pour la lecture de la bibliothèque : l'entrée multicanal au-dessus de deux canaux (le 5.1 de Roon complété à 8 compris), l'entrée stéréo pour deux, choisie au démarrage de la session et quand le nombre de canaux change
- L'agent du lecteur USB et l'application Android ne changent pas
-->

## 1.0.24-beta — 2026-12-04

- USB player: a Roon Bridge of the 1.8 generation (for a Roon server that cannot update to the current Bridge) is recognised as Roon: OPPO USB Music shows Roon as the source, its signal chain, and switches the OPPO to its USB input
- The Android app is unchanged
<!-- fr
- Lecteur USB : un Roon Bridge de génération 1.8 (pour un serveur Roon qui ne peut pas passer au Bridge actuel) est reconnu comme Roon : OPPO USB Music affiche Roon comme source, sa chaîne du signal, et passe l'OPPO sur son entrée USB
- L'application Android ne change pas
-->

## 1.0.23-beta — 2026-12-04

- The USB player can be a Roon output: a new option Roon (Roon Bridge), in the assistant and in Settings › USB player, installs Roon Labs' own Roon Bridge on the player (downloaded from Roon at install time, never bundled; removed when the option is turned off). The player then appears in Roon › Settings › Audio. The player's agent sees Roon open the DAC and reports the source "Roon": the app stops its own queue, switches the OPPO to its USB input, and shows "Roon" with the stream's format (PCM rate and channels, native DSD or DoP) in the signal chain and on the TV page. The newest player wins: Roon Bridge is stopped when MPD, AirPlay, Spotify or Tidal take the DAC, and started again when it is idle. The USB player needs an update (agent and installer); the Android app is unchanged
<!-- fr
- Le lecteur USB peut être une sortie Roon : une nouvelle option Roon (Roon Bridge), dans l'assistant et dans Réglages › Lecteur USB, installe sur le lecteur le Roon Bridge officiel de Roon Labs (téléchargé chez Roon à l'installation, jamais inclus ; retiré quand l'option est désactivée). Le lecteur apparaît alors dans Roon › Réglages › Audio. L'agent du lecteur voit Roon ouvrir le DAC et signale la source « Roon » : l'app arrête sa propre file, bascule l'OPPO sur son entrée USB, et affiche « Roon » avec le format du flux (fréquence et canaux PCM, DSD natif ou DoP) dans la chaîne du signal et sur la page TV. Le dernier arrivé gagne : Roon Bridge est arrêté quand MPD, AirPlay, Spotify ou Tidal prennent le DAC, et redémarré quand il est libre. Le lecteur USB doit être mis à jour (agent et installateur) ; l'application Android ne change pas
-->

## 1.0.22-beta — 2026-12-03

- The player's TV page (player patch 1.5): going up from the page onto any tab opens that section after half a second, as when moving along the tabs (OK was needed); the USB player and USB DAC chips show the number of channels
- The USB player's agent and the Android app are unchanged
<!-- fr
- La page TV de l'OPPO (patch 1.5) : en remontant de la page sur un onglet, sa rubrique s'ouvre après une demi-seconde, comme en se déplaçant le long des onglets (il fallait appuyer sur OK) ; les pastilles Lecteur USB et USB DAC indiquent le nombre de canaux
- L'agent du lecteur USB et l'application Android ne changent pas
-->

## 1.0.21-beta — 2026-12-03

- The player's TV page (player patch 1.5, with its capsule focus ring): the frame around the focused tab is rounded from the first moment; a hybrid SACD's album page offers its two areas (Multichannel / Stereo), the same setting as the web page's SACD priority
- The USB player's agent and the Android app are unchanged
<!-- fr
- La page TV de l'OPPO (patch 1.5, avec son cadre en pastille) : le cadre autour de l'onglet sélectionné est arrondi dès le premier instant ; la page d'un SACD hybride propose ses deux zones (Multicanal / Stéréo), le même réglage que la priorité SACD de la page web
- L'agent du lecteur USB et l'application Android ne changent pas
-->

## 1.0.20-beta — 2026-12-03

- The player's TV page (player patch 1.5): the white frame around the focused tab is rounded like the tabs themselves
- The USB player's agent and the Android app are unchanged
<!-- fr
- La page TV de l'OPPO (patch 1.5) : le cadre blanc autour de l'onglet sélectionné est arrondi comme les onglets eux-mêmes
- L'agent du lecteur USB et l'application Android ne changent pas
-->

## 1.0.19-beta — 2026-12-03

- The player's TV page (player patch 1.5): the focused tab gets the white frame the covers have, drawn by the player at once with the arrow; LEFT from the first column of the library (albums, artists) and from the radio list no longer jumps up to the filters
- The USB player's agent and the Android app are unchanged
<!-- fr
- La page TV de l'OPPO (patch 1.5) : l'onglet sélectionné a le cadre blanc des pochettes, dessiné par le lecteur tout de suite avec la flèche ; Gauche depuis la première colonne de la bibliothèque (albums, artistes) et depuis la liste des radios ne remonte plus sur les filtres
- L'agent du lecteur USB et l'application Android ne changent pas
-->

## 1.0.18-beta — 2026-12-03

- The player's TV page (player patch 1.5): the top bar's highlight moves at once with the arrow (drawn by the player itself, a light capsule like the buttons'); in the library, the A–Z bar jumps to the letter (names starting with punctuation broke it) and DOWN from the last visible row scrolls the albums and artists (the bar is now two columns, so it no longer catches the focus)
- The USB player's agent and the Android app are unchanged
<!-- fr
- La page TV de l'OPPO (patch 1.5) : la sélection du bandeau du haut suit la flèche tout de suite (dessinée par le lecteur lui-même, une pastille claire comme celle des boutons) ; dans la bibliothèque, la barre A–Z saute à la lettre (les noms commençant par une ponctuation la bloquaient) et Bas depuis la dernière rangée visible fait défiler les albums et les artistes (la barre est sur deux colonnes et n'attrape plus la sélection)
- L'agent du lecteur USB et l'application Android ne changent pas
-->

## 1.0.17-beta — 2026-12-03

- The player's TV page (player patch 1.5): faster navigation. Moving the focus no longer makes the page redraw everything (the scene only changes when its content does), the top bar's highlight and labels are drawn by the player (the background no longer changes along the tabs), and a section or a radio's background follows the focus once it rests for half a second
- The USB player's agent and the Android app are unchanged
<!-- fr
- La page TV de l'OPPO (patch 1.5) : navigation plus rapide. Déplacer la sélection ne fait plus tout redessiner (la scène ne change que si son contenu change), la pastille et les noms des onglets sont dessinés par le lecteur (le fond ne change plus le long des onglets), et une rubrique ou le fond d'une radio suit la sélection après une demi-seconde d'arrêt
- L'agent du lecteur USB et l'application Android ne changent pas
-->

## 1.0.16-beta — 2026-12-02

- The player's TV page (player patch 1.5): RETURN keeps the page while music plays (HOME leaves, and stops the music) and goes back to the OPPO's Home menu when nothing plays; an "OPPO settings" button opens the player's own Setup menu
- The USB player's agent and the Android app are unchanged
<!-- fr
- La page TV de l'OPPO (patch 1.5) : Retour garde la page pendant la lecture (Accueil quitte, et arrête la musique) et ramène à l'accueil de l'OPPO quand rien ne joue ; un bouton « Réglages de l'OPPO » ouvre le menu Setup de l'OPPO
- L'agent du lecteur USB et l'application Android ne changent pas
-->

## 1.0.15-beta — 2026-12-02

- The player's TV page (player patch 1.5): the USB DAC chip shows DSD64, DSD128… as the web page does (it read "DSD2"), and the progress bar has round ends
- The USB player's agent and the Android app are unchanged
<!-- fr
- La page TV de l'OPPO (patch 1.5) : la pastille USB DAC affiche DSD64, DSD128… comme la page web (elle affichait « DSD2 »), et la barre de progression a des bouts arrondis
- L'agent du lecteur USB et l'application Android ne changent pas
-->

## 1.0.14-beta — 2026-12-02

- The player's TV page (player patch 1.5): after a playback started from the page, the page now comes back instead of the player's Setup menu
- The USB player's agent and the Android app are unchanged
<!-- fr
- La page TV de l'OPPO (patch 1.5) : après une lecture lancée depuis la page, c'est bien la page qui revient, et non le menu Setup de l'OPPO
- L'agent du lecteur USB et l'application Android ne changent pas
-->

## 1.0.13-beta — 2026-12-02

- The player's TV page (player patch 1.5): when a playback started from the page switches the player to its USB input, whose own screen used to close the page, the page comes back by itself; the now-playing panel and the background show the Tidal album's cover or the radio's logo too; rounded focus (a capsule on rows and buttons, a ring on covers)
- The USB player's agent and the Android app are unchanged
<!-- fr
- La page TV de l'OPPO (patch 1.5) : quand une lecture lancée depuis la page fait passer l'OPPO sur son entrée USB, dont l'écran fermait la page, la page revient d'elle-même ; le panneau « En cours » et le fond montrent aussi la pochette de l'album Tidal ou le logo de la radio ; sélection arrondie (une pastille sur les lignes et les boutons, un liseré autour des pochettes)
- L'agent du lecteur USB et l'application Android ne changent pas
-->

## 1.0.12-beta — 2026-12-02

- The player's TV page, as seen on the TV with the player patch 1.5: texts sized for the player's own fonts, sections that change as soon as the tabs are moved along (no OK needed), a white pill on the focused tab and a light fill on the focused row, button or key (covers keep their frame), no large PNG (they came out blue on the player), darker backgrounds behind light pictures, and no sign the player's fonts lack
- The USB player's agent and the Android app are unchanged
<!-- fr
- La page TV de l'OPPO, telle que vue sur la TV avec le patch 1.5 : textes à la taille des polices de l'OPPO, rubriques qui changent dès qu'on se déplace sur les onglets (plus besoin d'OK), pastille blanche sur l'onglet choisi et fond clair sur la ligne, le bouton ou la touche choisis (les pochettes gardent leur cadre), plus de grands PNG (ils sortaient bleus sur l'OPPO), fonds assombris derrière les images claires, et plus aucun signe absent des polices de l'OPPO
- L'agent du lecteur USB et l'application Android ne changent pas
-->

## 1.0.11-beta — 2026-12-02

- The player's own TV page (player patch 1.4, coming) gets every page of its layout: the library with its filters, a grid of covers and an A–Z column, the artists and an artist page (facts, biography, play all, shuffle, artist radio, their albums), album pages with format pills, Tidal (mixes, new releases, favourite albums, hi-res, playlists, artists) with album, mix, playlist and artist pages, radios (favourites, Radio France, lossless, jazz) with logos, and a search across the library, Tidal and radios. Without the player patch 1.4 nothing changes
- The USB player's agent and the Android app are unchanged
<!-- fr
- La page TV de l'OPPO (patch du lecteur 1.4, à venir) reçoit toutes ses pages : bibliothèque avec filtres, grille de pochettes et colonne A–Z, artistes et page artiste (infos, biographie, tout lire, aléatoire, radio de l'artiste, ses albums), pages d'album avec pastilles de format, Tidal (mixes, nouveautés, albums favoris, hi-res, playlists, artistes) avec pages d'album, de mix, de playlist et d'artiste, radios (favoris, Radio France, sans perte, jazz) avec logos, et une recherche dans la bibliothèque, Tidal et les radios. Sans le patch 1.4, rien ne change
- L'agent du lecteur USB et l'application Android ne changent pas
-->

## 1.0.10-beta — 2026-12-02

- For the player's own TV page (player patch 1.4, coming): OPPO Music lays the page out and the player draws it. Home rows of covers, the library with filters, favourite radios, a search with an on-screen keyboard, album pages, what plays and the signal chain, with the background in the playing album's colours. Without the player patch 1.4 nothing changes
- The USB player's agent and the Android app are unchanged
<!-- fr
- Pour la page TV de l'OPPO (patch du lecteur 1.4, à venir) : OPPO Music compose la page et l'OPPO la dessine. Rangées de pochettes à l'accueil, bibliothèque avec filtres, radios favorites, recherche avec clavier à l'écran, pages d'album, lecture en cours et chaîne du signal, avec le fond aux couleurs de l'album joué. Sans le patch 1.4, rien ne change
- L'agent du lecteur USB et l'application Android ne changent pas
-->

## 1.0.9-beta — 2026-12-02

- With the player patch 1.2 (OPPO DAC 7.1's release): the player's own Setup menu gets an "OPPO Music" category, with the patch's settings (USB DAC multichannel, automatic updates, check for updates, restart the patch, its version, the DAC's firmware, this server). Every way OPPO Music installs the patch now says it comes from OPPO Music, which names the category; the patch updates itself as before
- The USB player's agent and the Android app are unchanged
<!-- fr
- Avec le patch du lecteur 1.2 (release d'OPPO DAC 7.1) : le menu Setup de l'OPPO gagne une catégorie « OPPO Music », avec les réglages du patch (multicanal USB DAC, mises à jour automatiques, chercher une mise à jour, relancer le patch, sa version, le firmware du DAC, ce serveur). Toutes les installations du patch par OPPO Music indiquent maintenant qu'elles viennent d'OPPO Music, ce qui nomme la catégorie ; le patch se met à jour comme avant
- L'agent du lecteur USB et l'application Android ne changent pas
-->

## 1.0.8-beta — 2026-12-01

- In a browser, a full screen button at the top right (as in Emby.Oppo's remote); once chosen, full screen comes back on the first touch each time the page is opened
- The USB player's agent and the Android app are unchanged
<!-- fr
- Dans un navigateur, un bouton plein écran en haut à droite (comme dans la télécommande d'Emby.Oppo) ; une fois choisi, le plein écran revient à la première touche à chaque ouverture de la page
- L'agent du lecteur USB et l'application Android ne changent pas
-->

## 1.0.7-beta — 2026-12-01

- After a play, "Starting…" until the sound comes (the OPPO opens its outputs first)
- The jailbreak step switches an OPPO in standby on, to read its firmware and region by itself
- The player patch's stick opens the tray when the install is done, as the jailbreak stick does
- The USB player's agent and the Android app are unchanged
<!-- fr
- Après une lecture, « Démarrage… » jusqu'à ce que le son arrive (l'OPPO ouvre d'abord ses sorties)
- L'étape du jailbreak allume un OPPO en veille pour lire seul son firmware et sa région
- La clé du patch du lecteur ouvre le tiroir une fois l'installation finie, comme la clé du jailbreak
- L'agent du lecteur USB et l'application Android ne changent pas
-->

## 1.0.6-beta — 2026-12-01

- For a player not jailbroken yet: the assistant's new step 5 prepares one USB stick on the USB player that backs up the player's memory, jailbreaks it (the community's free automatic jailbreak, for the player's region read on the OPPO) and installs the player patch; the stick comes back to the Pi, which reads what happened and keeps the player's backup on the server. Without a Pi yet: the same stick as a zip. The community's files come unchanged from run51/oppo-udp20x-files, each one checked
- A jailbroken player without SSH gets the player patch's stick the same way, from the Pi
- Step 1 says the player's firmware and whether it is jailbroken; the step ticks itself when it is
- Settings: back to OPPO's own player firmware (undoing the jailbreak), with a stick the Pi prepares
- Home: a warning when the player patch was installed but does not run (another mod took its place at the OPPO's start-up), with the way to install it again
- The USB player's agent is updated with it (it writes and reads the sticks): update the USB player first
- The Android app is unchanged (1.0.2-beta)
<!-- fr
- Pour un lecteur pas encore jailbreaké : la nouvelle étape 5 de l'assistant prépare sur le lecteur USB une seule clé qui sauvegarde la mémoire du lecteur, le jailbreake (le jailbreak gratuit et automatique de la communauté, pour la région lue sur l'OPPO) et installe le patch du lecteur ; la clé revient sur le Pi, qui lit ce qui s'est passé et garde la sauvegarde du lecteur sur le serveur. Sans Pi : la même clé en zip. Les fichiers de la communauté viennent tels quels de run51/oppo-udp20x-files, chacun vérifié
- Un lecteur jailbreaké sans SSH reçoit la clé du patch de la même façon, par le Pi
- L'étape 1 indique le firmware du lecteur et s'il est jailbreaké ; l'étape se coche d'elle-même s'il l'est
- Réglages : retour au firmware d'OPPO du lecteur (annuler le jailbreak), avec une clé que le Pi prépare
- Accueil : un avertissement quand le patch du lecteur était installé mais ne tourne pas (un autre module a pris sa place au démarrage de l'OPPO), avec le moyen de le réinstaller
- L'agent du lecteur USB est mis à jour avec elle (il écrit et lit les clés) : mettre à jour le lecteur USB d'abord
- L'application Android ne change pas (1.0.2-beta)
-->

## 1.0.5-beta — 2026-12-01

- Synology package (DSM 7, no Container Manager needed): `oppo-usb-music-1.0.5-beta.spk` with each release, installed from the Package Center (Manual Install); it needs Python 3.11 from SynoCommunity. See the README's "On a Synology"
- The library says when the app may not read the music folder (on a Synology: the permission to give) or cannot find it, and tries again by itself: the albums appear as soon as it can
- Settings: a field the page does not send keeps its value
- The Android app is unchanged (1.0.2-beta)
<!-- fr
- Paquet Synology (DSM 7, sans Container Manager) : `oppo-usb-music-1.0.5-beta.spk` avec chaque version, installé depuis le Centre de paquets (Installation manuelle) ; il demande Python 3.11 de SynoCommunity. Voir « On a Synology » dans le README
- La bibliothèque dit quand l'application n'a pas le droit de lire le dossier de musique (sur un Synology : l'autorisation à donner) ou ne le trouve pas, et réessaie d'elle-même : les albums apparaissent dès qu'elle peut
- Réglages : un champ que la page n'envoie pas garde sa valeur
- L'application Android ne change pas (1.0.2-beta)
-->

## 1.0.4-beta — 2026-12-01

- Settings › USB player › Player's options: AirPlay, Spotify Connect, UPnP and the player's name, changed without reinstalling
- MPD no longer aborts at every stop (a fault of the SACD build's DSDIFF and disc image decoders): its state is saved again
- MusicBrainz finds the albums kept as one folder per disc ("… · CD 04 - …", "2CD", "90_98" for "90/98")
- What's new shows in French when the app is in French
- Settings: "Save" shows only once a setting is changed (it covered the buttons under it)
- Fix: saved settings could make the server give the USB player a Docker-internal address (Tidal and the radio stopped)
- Home: the new-version banner no longer touches the greeting
- The Android app is unchanged (1.0.2-beta)
<!-- fr
- Réglages › Lecteur USB › Options du lecteur : AirPlay, Spotify Connect, UPnP et le nom du lecteur, modifiables sans réinstaller
- MPD ne plante plus à chaque arrêt (un défaut des décodeurs DSDIFF et images disque de la version SACD) : son état est de nouveau enregistré
- MusicBrainz trouve les albums rangés en un dossier par disque (« … · CD 04 - … », « 2CD », « 90_98 » pour « 90/98 »)
- Les nouveautés s'affichent en français quand l'application est en français
- Réglages : « Enregistrer » n'apparaît qu'après une modification (la barre cachait les boutons en dessous)
- Correctif : l'enregistrement des réglages pouvait donner au lecteur USB une adresse interne à Docker (Tidal et la radio ne passaient plus)
- Accueil : le bandeau de nouvelle version ne colle plus au titre
- L'application Android ne change pas (1.0.2-beta)
-->

## 1.0.3-beta — 2026-12-01

- The player bar at the bottom (wide screens) has a Stop button
- Fix: an album with a disc image and loose tracks did not open ("Failed to fetch")
- Fix: the setup assistant's welcome read "A Raspberry Pi 4 or 5" instead of "What you need"
- The texts name jb_overlay, not the jailbreak, where SSH, Telnet and the root password come from it
- The Android app is unchanged (1.0.2-beta)

## 1.0.2-beta — 2026-12-01

- Android app 1.0.2-beta: notifications for a new version of OPPO USB Music (the app and the USB player), a new Android app, and the OPPO's patch failing to update itself; the phone asks its server every 3 hours, touching one opens Settings › Updates
- MPD leaves out a NAS's thumbnails and recycle bins (@eaDir, #recycle, $RECYCLE.BIN, .AppleDouble…), in every library
- An MPD indexing cut short (an update of the USB player, a power cut) goes on by itself

## 1.0.1-beta — 2026-12-01

- First-setup assistant: finds the OPPO and the amplifier on the network, checks the OPPO's IP control and player patch, then the USB player
- The OPPO's player patch from the app: installed over the network on a jailbroken OPPO with SSH (jb_overlay's default password tried by itself), or as a ready USB stick; it then updates itself from OPPO USB Music
- The OPPO's USB DAC firmware written by the USB player: the USB DAC 7.1 (8 channels) or back to OPPO's own 1.18, with each step shown and a recovery when the chip does not come back
- Test of the 8 channels: two short beeps on each speaker, from the assistant
- Nothing of the music lost at the start: the OPPO keeps its outputs muted for about 3.5 s when a USB stream starts, so MPD plays 4 s of silence first
- Pause keeps the OPPO's DAC open: playing again is immediate
- Music share: SMB shares are found too, and come first when the music is on a FUSE disk (NTFS, Unraid's user shares), on which NFS loses its files now and then
- USB player setup: this server's own shares are tried first, the install's log stays open, the player's dot shows whether it answers, a library reads "being indexed" while MPD indexes
- MPD's indexing on the USB player shows in the progress lines (how many folders, where it is): the first time, it takes an hour or more
- MusicBrainz: a lookup that keeps failing waits longer each time (1 hour, then 1 to 7 days), restarts included; the app tells MusicBrainz who it is
- Fixes: MPD recognised as the DAC's owner (a phone's player could not take the DAC from it); a firmware written was reported as failed
- The Android app is unchanged (1.0.0-beta)

## 1.0.0-beta — 2026-11-30

First public version: the OPPO UDP-205 as the DAC of a music system, through its USB DAC input.

- Library: FLAC, DSF/DFF, WAV, ALAC, AIFF… and SACD disc images played as they are (DSD native, DST decoded), multichannel up to 7.1
- The signal path from the file to the OPPO's DAC and the amplifier, as it really happens
- Tidal with your own account, internet radio (lossless stations first), endless play and radios learnt from your listening
- DSP on the USB player: parametric EQ and upsampling in the source's own family; DSD always untouched
- Volume (Denon or the OPPO's own), the whole chain on or off in one tap, Pure Audio, the OPPO's remote
- Install the USB player from the app: it finds the Raspberry Pi, checks it, finds your music share and installs everything
- MPD with SACD support comes ready-built (Debian 13 / Raspberry Pi OS, arm64 and amd64)
- Updates from the app: a new version shows on the home page, one button updates the app and the USB player
- Android app: lock-screen controls, the phone's volume keys, finds the server by itself
- English and French
