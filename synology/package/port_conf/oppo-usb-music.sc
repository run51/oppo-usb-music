[oppo-usb-music]
title="OPPO USB Music"
desc="OPPO USB Music"
port_forward="no"
dst.ports="8098,4360/tcp"

[oppo-usb-music-remote]
title="OPPO USB Music (remote access)"
desc="OPPO USB Music: the remote access port (mutual TLS, paired phones only). The one port to forward on the router when the server cannot open it itself by UPnP."
port_forward="yes"
dst.ports="8099/tcp"

[oppo-usb-music-pairing]
title="OPPO USB Music (pairing, home network only)"
desc="OPPO USB Music: the pairing port, open for 5 minutes while a phone is being paired. Allow it from the home network only; never forward it on the router."
port_forward="no"
dst.ports="8100/tcp"
