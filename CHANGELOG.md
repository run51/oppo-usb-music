# Changelog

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
