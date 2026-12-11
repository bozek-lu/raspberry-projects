#!/bin/bash
# Certificate for https://homepi.local:8448 (talk.py), so browsers allow the microphone at home without
# Tailscale. Makes a small certificate authority once (tls/ca.crt) and a certificate signed by it; run before
# every start of the service, it renews the certificate when less than 60 days are left.
#
# A device trusts it after installing ca.crt (https://homepi.<tailnet>.ts.net:8447/ca.crt). The CA can only
# vouch for homepi.local (name constraint), so it is no use against any other site even if its key leaked.
# The keys stay in tls/ on the Pi and are never committed (.gitignore, sync-filter.txt).
set -euo pipefail
cd "$(dirname "$0")"
umask 077
mkdir -p tls
cd tls

if [ ! -f ca.key ]; then
	openssl ecparam -name prime256v1 -genkey -noout -out ca.key
	openssl req -x509 -new -key ca.key -sha256 -days 3650 -out ca.crt -subj "/CN=homepi local CA" \
		-addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
		-addext "keyUsage=critical,keyCertSign,cRLSign" \
		-addext "nameConstraints=critical,permitted;DNS:homepi.local"
	rm -f homepi.crt
fi

if [ ! -f homepi.crt ] || ! openssl x509 -checkend $((60 * 86400)) -noout -in homepi.crt >/dev/null; then
	openssl ecparam -name prime256v1 -genkey -noout -out homepi.key
	openssl req -new -key homepi.key -subj "/CN=homepi.local" -out homepi.csr
	openssl x509 -req -in homepi.csr -CA ca.crt -CAkey ca.key -CAcreateserial -sha256 -days 397 -out homepi.crt \
		-extfile <(printf '%s\n' "basicConstraints=critical,CA:FALSE" "keyUsage=critical,digitalSignature" \
			"extendedKeyUsage=serverAuth" "subjectAltName=DNS:homepi.local")
	rm -f homepi.csr
fi
chmod 644 ca.crt homepi.crt
