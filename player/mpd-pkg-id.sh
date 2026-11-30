#!/bin/sh
# Prints the id of this MPD build (sources, patch, options, dependencies). The prebuilt package carries it in its
# version (…+oppo.<id>~<release>): install.sh only uses a package whose id matches its own files.
HERE=$(cd "$(dirname "$0")" && pwd)
cat "$HERE/build-mpd-sacd.sh" "$HERE/mpd-oppo.patch" "$HERE/mpd-build-deps.txt" | sha256sum | cut -c1-10
