#!/bin/bash
# Plain-JVM checks of the Android-free logic (paths, seek arithmetic, sequential window, block reader).
set -e
cd "$(dirname "$0")"
OUT=$(mktemp -d)
javac -d "$OUT" ../src/fr/cinema/oppo/usbmusic/{RemotePaths,PlaybackLevels,SeqBuffer,BlockReader,Endpoints,PairingState,DiagLog,DownloadCore,DrainCore,OfflinePolicy,QueueOps,RadioQueue,Startup,Budget,LiveLoopback,IcyTitle,AutoTree,AutoCallers,AutoSearch,AutoQueue,AutoLines,GaplessInfo,PcmTrim,PlayLedger,EnginePlan}.java LogicTest.java GaplessTests.java
java -cp "$OUT" fr.cinema.oppo.usbmusic.LogicTest
rm -rf "$OUT"
