# CI: a "fake Raspberry Pi" for the install assistant's test: Debian 13, SSH, the user "pi" with a password (as
# Raspberry Pi Imager makes it, but here sudo asks for the password), no systemd (systemctl does nothing).
FROM debian:trixie
RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends openssh-server sudo ca-certificates hostname >/dev/null \
 && rm -rf /var/lib/apt/lists/* \
 && useradd -m -s /bin/bash -G sudo pi && echo 'pi:raspberry-test' | chpasswd \
 && mkdir -p /run/sshd && ssh-keygen -A \
 && printf '#!/bin/sh\nexit 0\n' >/usr/local/sbin/systemctl && chmod 755 /usr/local/sbin/systemctl
CMD ["/usr/sbin/sshd", "-D", "-e"]
