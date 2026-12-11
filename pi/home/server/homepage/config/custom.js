// Links follow the address the dashboard was opened with. services.yaml uses the Tailscale name
// (HOMEPAGE_VAR_TAILNET); opened on the LAN (homepi.local or its LAN IP), links go to the same LAN host:
//   http://homepi.<tailnet>.ts.net:PORT  ->  http://<this host>:PORT   (those ports listen on the LAN)
//   https://homepi.<tailnet>.ts.net:8445 ->  http://<this host>:8096   (piano tutor, plain http at home)
//   https://homepi.<tailnet>.ts.net:8446 ->  http://tab5.local/        (Tab5 page; its own links, live
//                                                                       camera included, are relative)
// Actual (:443), Vaultwarden (:8443) and Paperless (:8444) stay on Tailscale: they only listen on the
// Pi itself and need HTTPS. So does the walkie-talkie (:8447): browsers give the microphone only to https
// pages. At home without Tailscale it is https://homepi.local:8448 (its CA has to be installed first).
(() => {
	const here = location.hostname;
	if (here.endsWith(".ts.net") || /^100\./.test(here)) return;
	// tailnet HTTPS port -> LAN port on this host, or a whole LAN address
	const HTTPS_TO_LAN = { "8445": "8096", "8446": "http://tab5.local/" };

	function local(href) {
		let url;
		try { url = new URL(href); } catch { return href; }
		if (!/^homepi\.[^.]+\.ts\.net$/.test(url.hostname)) return href;
		if (url.protocol === "http:") {
			url.hostname = here;
			return url.toString();
		}
		const lanPort = HTTPS_TO_LAN[url.port];
		if (lanPort && lanPort.startsWith("http")) {
			return new URL(url.pathname + url.search, lanPort).toString();
		}
		if (lanPort) {
			url.protocol = "http:";
			url.hostname = here;
			url.port = lanPort;
			return url.toString();
		}
		return href;
	}

	function fix(root) {
		for (const a of root.querySelectorAll ? root.querySelectorAll(`a[href*="${TAILNET}"]`) : []) {
			const href = local(a.href);
			if (href !== a.href) a.href = href;
		}
	}

	// Homepage renders with React: fix links as they appear, and once more right before a click
	new MutationObserver(changes => {
		for (const change of changes) for (const node of change.addedNodes) if (node.nodeType === 1) fix(node);
	}).observe(document.documentElement, { childList: true, subtree: true });
	document.addEventListener("click", e => {
		const a = e.target.closest && e.target.closest("a[href]");
		if (a) a.href = local(a.href);
	}, true);
	fix(document);
})();
