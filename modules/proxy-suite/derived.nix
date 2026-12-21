{
  lib,
  cfg,
}:

let
  proxyCfg = cfg.proxy;
  # Host paths: /var/lib/proxy-suite and /run on a system install.
  inherit (cfg.host) stateDir runtimeDir;
  singBoxCfg = proxyCfg // {
    enable = singBoxEnabled;
    package = proxyCfg.singBox.package;
    clashApiPort = proxyCfg.singBox.clashApiPort;
  };
  xrayCfg = proxyCfg.xray;
  proxyEnabled = proxyCfg.enable;
  # The local SOCKS5/HTTP listener's unit. Off with proxy.socks.enable = false, which
  # proxy.tun.only implies: the TUN runs its own backend and needs no listener.
  socksEnabled = proxyEnabled && proxyCfg.socks.enable && !proxyCfg.tun.only;
  # "hybrid" runs both; the pure* flags are what backend-specific code branches on.
  singBoxEnabled = proxyEnabled && proxyCfg.backend != "xray";
  xrayEnabled = proxyEnabled && proxyCfg.backend != "sing-box";
  hybridEnabled = proxyEnabled && proxyCfg.backend == "hybrid";
  pureXrayEnabled = proxyEnabled && proxyCfg.backend == "xray";
  activeBackend = if proxyEnabled then proxyCfg.backend else null;
  perAppRoutingCfg = cfg.perAppRouting;
  globalTun = proxyCfg.tun;
  globalTproxy = proxyCfg.tproxy;
  # Forwarding for what gateway clients send that TProxy does not take (ping, the LAN itself).
  tproxyLanSysctl =
    lib.optionalAttrs (proxyEnabled && globalTproxy.enable && globalTproxy.lanInterfaces != [ ])
      (
        {
          "net.ipv4.ip_forward" = 1;
        }
        // lib.optionalAttrs proxyCfg.ipv6 {
          "net.ipv6.conf.all.forwarding" = 1;
        }
      );
  # The same for mitm.interfaces' guests: only their TCP is taken.
  mitmInterfacesSysctl = lib.optionalAttrs mitmInterfacesEnabled (
    {
      "net.ipv4.ip_forward" = 1;
    }
    // lib.optionalAttrs proxyCfg.ipv6 {
      "net.ipv6.conf.all.forwarding" = 1;
    }
  );
  # proxy.routing.ruleSets, with the format settled and the file sing-box reads.
  ruleSets = lib.mapAttrsToList (
    name: rs:
    let
      format =
        if rs.format != null then
          rs.format
        else if lib.hasSuffix ".srs" (lib.head (lib.splitString "?" rs.url)) then
          "binary"
        else
          "source";
    in
    rs
    // {
      inherit name format;
      path = "${constants.ruleSetsDir}/${name}.${if format == "binary" then "srs" else "json"}";
      # Its domain rules only, for DNS rules: sing-box 1.14 refuses an IP-only rule set there,
      # and a legacy address filter would send every other name to that rule's server first.
      dnsPath = "${constants.ruleSetsDir}/${name}.dns.json";
    }
  ) proxyCfg.routing.ruleSets;
  ruleSetsEnabled = proxyEnabled && ruleSets != [ ];
  # Every autonomous system the configuration routes by (proxy.routing's buckets, its rules and
  # the outbounds' own routing). Runtime rules add theirs at start (routing-runtime.nix).
  declaredAsns = lib.unique (
    lib.concatMap (bucket: proxyCfg.routing.${bucket}.asns) [
      "proxy"
      "direct"
      "block"
    ]
    ++ lib.concatMap (rule: rule.asns) proxyCfg.routing.rules
    ++ lib.concatMap (ob: ob.routing.asns) proxyCfg.outbounds
  );
  # An ASN's address list, as a sing-box source rule set (asn.nix fetches them).
  asnTag = n: "asn-${toString n}";
  asnPath = n: "${constants.asnDir}/asn-${toString n}.json";
  # Some global tunnel for it to guard.
  killSwitchEnabled =
    cfg.killSwitch.enable
    && (proxyEnabled && (globalTun.enable || globalTproxy.enable) || awgGlobalAvailable);
  # Fetches that go directly, past it, when the tunnel cannot carry them (killSwitch.directFallbacks).
  killSwitchDirectFallbacks = killSwitchEnabled && cfg.killSwitch.directFallbacks;
  perAppRoutingTun = cfg.perAppRouting.tun;
  perAppRoutingTproxy = cfg.perAppRouting.tproxy;
  zapretCfg = cfg.zapret;
  zapretEngine = cfg.zapret.engine;
  perAppZapretCfg = cfg.perAppRouting.zapret;
  userControlCfg = cfg.userControl;
  sshProxyCfg = cfg.sshProxy;
  sshProxyOutboundTag = "ssh-proxy";
  sshProxyOutboundEnabled = sshProxyCfg.enable && sshProxyCfg.asOutbound;
  # Only sing-box dials SSH natively; XRay and standalone tunnels use the OpenSSH unit.
  sshProxyNativeOutbound = sshProxyOutboundEnabled && !pureXrayEnabled;
  sshProxyUnitEnabled = sshProxyCfg.enable && !sshProxyNativeOutbound;
  # The local proxy as the other services dial it: a wildcard listener is reached on loopback.
  # (The secret itself stays with whoever needs it on disk: derived.nix has no pkgs.)
  localProxy =
    let
      auth = proxyCfg.listener.auth;
      host =
        if
          builtins.elem proxyCfg.listener.address [
            "0.0.0.0"
            "::"
            ""
          ]
        then
          "127.0.0.1"
        else
          proxyCfg.listener.address;
    in
    {
      inherit auth host;
      hostPart = if lib.hasInfix ":" host then "[${host}]" else host;
      authEnabled = auth.username != null && (auth.password != null || auth.passwordFile != null);
    };

  # WARP devices: one "warp" unless warp.devices or warp.instances name more. The first keeps
  # what a single device had (its registration unit, state dir and ports), so a registration
  # made before carries over.
  warpDeviceNames =
    if cfg.warp.instances != null then
      map (i: "warp-${toString i}") (lib.range 1 cfg.warp.instances)
    else if cfg.warp.devices != { } then
      builtins.attrNames cfg.warp.devices
    else
      [ "warp" ];
  warpDevices = lib.imap0 (
    index: tag:
    let
      device =
        cfg.warp.devices.${tag} or {
          configFile = null;
          endpoint = null;
        };
      first = index == 0;
      configFile =
        if device.configFile != null then
          device.configFile
        else if first then
          cfg.warp.configFile
        else
          null;
      stateSubdir = if first then "warp" else "warp/${tag}";
    in
    {
      inherit
        tag
        first
        configFile
        stateSubdir
        ;
      endpoint = if device.endpoint != null then device.endpoint else cfg.warp.endpoint;
      # Tried in turn, after the profile's own, when the tunnel stops answering: none when an
      # endpoint is pinned.
      endpointCandidates =
        if device.endpoint != null || cfg.warp.endpoint != null then [ ] else cfg.warp.endpoints;
      # Without a configFile, its registration unit registers with wgcf into its state dir.
      autoRegister = cfg.warp.enable && configFile == null;
      profilePath =
        if configFile != null then configFile else "${stateDir}/${stateSubdir}/wgcf-profile.conf";
      registerUnit = if first then "proxy-suite-warp" else "proxy-suite-warp-register-${tag}";
      tunnelUnit = if first then "proxy-suite-warp-tunnel" else "proxy-suite-warp-tunnel-${tag}";
      # Loopback SOCKS listener of the sing-box tunnel, which the outbound dials, and its
      # "direct-in" listener, which tells a blocked WARP from a dead uplink.
      tunnelPort = if first then 18538 else 18900 + 2 * (index - 1);
      directPort = if first then 18539 else 18901 + 2 * (index - 1);
    }
  ) warpDeviceNames;
  warpCfg =
    cfg.warp
    // (builtins.head warpDevices)
    // {
      devices = warpDevices;
      autoRegister = builtins.any (d: d.autoRegister) warpDevices;
      # Two or more: "warp" is a group of them (warp.nix).
      grouped = builtins.length warpDevices > 1;
    };
  warpOutboundTag = "warp";
  # The sing-box tunnel; "userspace" and "interface" come in through the AmneziaWG profile list.
  warpOutboundEnabled = warpCfg.enable && warpCfg.asOutbound == "singBox";
  torCfg = cfg.tor // {
    # tor's DataDirectory; the onion service keeps its keys and hostname under it.
    dataDir = "${stateDir}/tor";
    onionDir = "${stateDir}/tor/onion";
  };
  torOutboundTag = "tor";
  torOutboundEnabled = torCfg.enable && torCfg.asOutbound;
  torRouteOnion = torOutboundEnabled && torCfg.routeOnion && proxyEnabled;
  mitmCfg = cfg.mitm // {
    # mitmproxy's confdir: its CA, config.yaml and saved flows, its own user's alone.
    dataDir = "${stateDir}/mitm";
    # What proxy-ctl changed without a rebuild (settings.json), over the options.
    settingsDir = "${stateDir}/mitm.d";
    # The public half of the CA, for whatever is to trust it.
    publicDir = "${runtimeDir}/proxy-suite-mitm";
    # mitm.requestLog's: mitmproxy's user writes it, the mitm scope's groups read it. In
    # memory, inside the runtime directory and gone with it; or kept beside the state.
    requestLogDir =
      if cfg.mitm.requestLog.persist then
        "${stateDir}/mitm-requests"
      else
        "${runtimeDir}/proxy-suite-mitm/requests";
    # mitm.attach's socket, in a directory of its own inside the runtime directory: the
    # request log's readers connect to it, nobody else reaches it.
    attachDir = "${runtimeDir}/proxy-suite-mitm/attach";
    # What `proxy-ctl mitm addon load` left for mitmproxy to run: root's, or the mitm
    # scope's with mitm.addons.userControl. Root hands mitmproxy a copy as it starts.
    addonsDir = "${stateDir}/mitm-addons.d";
    # mitm.udp: the tunnel's keys, root's, drawn once (ensureMitmWireguardKeys): mitmproxy's
    # and the backend's, with their public halves.
    wireguardKeysFile = "${stateDir}/mitm-wireguard.json";
  };
  mitmOutboundTag = "mitm";
  # With the proxy it is an outbound whose own traffic comes back into the backend; without,
  # a proxy of its own that dials by itself.
  mitmOutboundEnabled = mitmCfg.enable && proxyEnabled;
  # Where the backend sends what comes back, switched by `proxy-ctl mitm upstream`.
  mitmUpstreamSelector = "proxy-suite-mitm-upstream";
  mitmListenerEnabled = mitmCfg.enable && mitmCfg.listener.enable;
  mitmListenerAuth =
    mitmCfg.listener.auth.username != null && mitmCfg.listener.auth.passwordFile != null;
  # A wildcard listener is reached on loopback, as localProxy's.
  mitmListenerHost =
    if
      builtins.elem mitmCfg.listener.address [
        "0.0.0.0"
        "::"
      ]
    then
      "127.0.0.1"
    else
      mitmCfg.listener.address;
  mitmInterfacesEnabled = mitmOutboundEnabled && mitmCfg.interfaces != [ ];
  # mitm.udp: the backend's endpoint into mitmproxy's WireGuard listener, and its listener
  # for the UDP mitmproxy sends on. Root only: that UDP is marked by its user to come back.
  mitmUdpEnabled = mitmOutboundEnabled && mitmCfg.udp.enable;
  mitmUdpTag = "mitm-udp";
  # The unit that puts both in place: mitm.interfaces' divert and mitm.udp's return.
  mitmRoutingEnabled = mitmInterfacesEnabled || mitmUdpEnabled;
  # The interfaces whose devices' traffic is diverted with TProxy as it comes in: on a bridge,
  # bridge netfilter undoes that (proxy.tproxy.bridgeNetfilter), which is turned off only for
  # these.
  divertedInterfaces =
    lib.optionals mitmInterfacesEnabled mitmCfg.interfaces
    ++ lib.optionals (proxyEnabled && cfg.proxy.tproxy.enable) cfg.proxy.tproxy.lanInterfaces;
  bridgeNetfilterOff =
    cfg.proxy.tproxy.bridgeNetfilter == "off" && cfg.host.privileged && divertedInterfaces != [ ];

  # Joiners in name order, each an outbound on a loopback SOCKS listener of its own.
  whitelistBypassCfg = cfg.whitelistBypass;
  whitelistBypassJoiners = lib.optionals whitelistBypassCfg.enable (
    lib.imap0 (
      i: tag:
      whitelistBypassCfg.joiners.${tag}
      // {
        inherit tag;
        # Past the AmneziaWG listeners' loopback inbounds (awgInboundBasePort, 18700 up).
        port = 18750 + i;
      }
    ) (builtins.attrNames whitelistBypassCfg.joiners)
  );

  # Two ports per "singBox" or "userspace" AmneziaWG outbound, above the autoProxy prober's own
  # listeners (proxy.autoProxy.probeBasePort, 18540 by default, one per exit):
  # both bind loopback, so an overlap leaves whichever unit starts second dead.
  awgTunnelBasePort = 18600;

  # AmneziaWG profiles are either global (proxy-ctl awg on) or outbounds tagged with their name.
  awgProfiles = lib.optionalAttrs cfg.amneziaWg.enable cfg.amneziaWg.profiles;
  awgGlobalProfiles = lib.filterAttrs (_: profile: profile.asOutbound == null) awgProfiles;
  awgOutbounds = lib.imap0 (
    index: name:
    let
      profile = awgProfiles.${name};
    in
    {
      inherit name;
      tag = name;
      kind = profile.asOutbound;
      interface = profile.interfaceName;
      inherit (profile) domainStrategy;
      # Loopback listeners of a "singBox" or "userspace" tunnel, as warpCfg.tunnelPort/directPort
      # (only sing-box listens on directPort).
      tunnelPort = awgTunnelBasePort + 2 * index;
      directPort = awgTunnelBasePort + 1 + 2 * index;
      # Only an "interface" one routes by it, and by this mark the apps sent into it.
      routeTable = constants.awgOutboundRouteTableBase + index;
      perAppFwmark = constants.awgPerAppFwmarkBase + index;
      perAppDnsPort = constants.awgPerAppDnsBasePort + index;
    }
  ) (builtins.filter (name: awgProfiles.${name}.asOutbound != null) (builtins.attrNames awgProfiles));
  awgInterfaceOutbounds = builtins.filter (ob: ob.kind == "interface") awgOutbounds;
  # Added with proxy-ctl at runtime: global profiles (`awg add`), as template instances
  # sharing runtime.interfaceName, need root; outbounds (`proxy outbounds add`) run in
  # wireproxy template instances, which the supervisor cannot template.
  awgRuntimeEnabled = cfg.amneziaWg.enable && cfg.amneziaWg.runtime.enable;
  awgRuntimeGlobal = awgRuntimeEnabled && cfg.host.privileged;
  awgRuntimeOutbounds = awgRuntimeEnabled && proxyEnabled && cfg.host.serviceManager != "supervisor";

  # The loopback hops the backends dial (tunnels, Tor, joiners, OpenSSH -D, the sidecar):
  # on a root host only proxy-suite-daemon and root reach them (constants.daemonMetadataGuard).
  hopPorts = lib.unique (
    lib.optionals warpOutboundEnabled (
      lib.concatMap (d: [
        d.tunnelPort
        d.directPort
      ]) warpDevices
    )
    ++ lib.concatMap (ob: [
      ob.tunnelPort
      ob.directPort
    ]) awgTunnelOutbounds
    ++ lib.optionals awgRuntimeOutbounds (
      lib.genList (i: constants.awgRuntimeTunnelBasePort + i) constants.awgRuntimeTunnelSlots
    )
    ++ lib.optional torOutboundEnabled torCfg.socksPort
    ++ lib.optional mitmOutboundEnabled mitmCfg.port
    # mitm.udp's relay for the TUN backends.
    ++ lib.optional mitmUdpEnabled mitmCfg.udp.relayPort
    ++ map (j: j.port) whitelistBypassJoiners
    ++ lib.optional (sshProxyOutboundEnabled && !sshProxyNativeOutbound) sshProxyCfg.listener.port
    ++ lib.optionals hybridEnabled (builtins.attrValues constants.xraySidecarPorts)
  );
  # Of those, ones on an AmneziaWG interface of their own (`outbounds add --interface`): root only.
  awgRuntimeIfaceOutbounds = awgRuntimeOutbounds && cfg.host.privileged;
  # Some global profile may run: declared, or added at runtime.
  awgGlobalAvailable = awgGlobalProfiles != { } || awgRuntimeGlobal;
  # Profiles run behind a loopback SOCKS hop rather than an interface.
  awgTunnelOutbounds = builtins.filter (ob: ob.kind != "interface") awgOutbounds;
  # `proxy-ctl apps run --via <tag>` straight into an "interface" outbound: the marks it gives
  # the apps, which the other per-app and global chains let past.
  perAppViaInterfaceOutbounds = lib.optionals (
    cfg.perAppRouting.enable && cfg.host.privileged
  ) awgInterfaceOutbounds;
  perAppViaRuntime = cfg.perAppRouting.enable && awgRuntimeIfaceOutbounds;
  # Or a global profile (declared, or added with `awg add`), brought up for the apps alone.
  perAppViaProfiles =
    cfg.perAppRouting.enable && cfg.host.privileged && (awgGlobalProfiles != { } || awgRuntimeGlobal);
  # A per-app profile's `outbound`: "awg:<name>" a global profile, "outbound:<tag>" an
  # outbound, a bare name whichever it is. { kind; name; } with kind "awg", "outbound" or "".
  perAppViaTarget =
    outbound:
    let
      parts = builtins.match "(awg|outbound):(.*)" outbound;
    in
    if parts == null then
      {
        kind = "";
        name = outbound;
      }
    else
      {
        kind = builtins.head parts;
        name = builtins.elemAt parts 1;
      };
  # Whether it takes the app into an AmneziaWG interface directly ("interface" outbound, or a
  # global profile, perhaps one `awg add` adds), with no per-app method; and whether a bare
  # name is both a global profile and a declared outbound.
  perAppViaDirect =
    outbound:
    let
      target = perAppViaTarget outbound;
    in
    (target.kind != "awg" && builtins.any (ob: ob.tag == target.name) perAppViaInterfaceOutbounds)
    || (
      target.kind != "outbound"
      && perAppViaProfiles
      && (builtins.hasAttr target.name awgGlobalProfiles || target.kind == "awg")
    );
  perAppViaAmbiguous =
    outbound:
    let
      target = perAppViaTarget outbound;
    in
    target.kind == ""
    && builtins.hasAttr target.name awgGlobalProfiles
    && builtins.elem target.name (map (ob: ob.tag) proxyCfg.outbounds);
  # `apps run --via` any other outbound: a pin slot of per-app TProxy or TUN, which the
  # backend sends to that outbound through a selector (sing-box only, for its Clash API).
  perAppPinSlots = cfg.perAppRouting.via.pinSlots;
  perAppPinEnabled =
    cfg.perAppRouting.enable && singBoxEnabled && cfg.host.privileged && perAppPinSlots > 0;
  perAppPinTproxy = perAppPinEnabled && cfg.perAppRouting.tproxy.enable;
  perAppPinTun = perAppPinEnabled && cfg.perAppRouting.tun.enable;
  perAppViaMarks =
    map (ob: ob.perAppFwmark) perAppViaInterfaceOutbounds
    ++ lib.optionals perAppViaRuntime (
      lib.genList (slot: constants.awgRuntimeIfacePerAppFwmarkBase + slot) constants.awgRuntimeIfaceSlots
    )
    ++ lib.optionals perAppViaProfiles (
      lib.genList (slot: constants.awgAppPerAppFwmarkBase + slot) constants.awgAppSlots
    );

  proxyInboundsCfg = cfg.inbounds;
  proxyInboundsEnabled = proxyInboundsCfg.enable;

  # Listeners as a list, with `via` resolved against the default.
  # By order, then tag: the attrset yields tags alphabetically and the sort is stable.
  proxyInbounds = builtins.sort (a: b: a.listener.order < b.listener.order) (
    lib.mapAttrsToList (tag: listener: {
      inherit tag listener;
      via = if listener.via == null then proxyInboundsCfg.routing.via else listener.via;
    }) proxyInboundsCfg.listeners
  );

  # inbounds.runtime: listeners added with proxy-ctl may exit by these, so everything built
  # per exit (rules, outbounds, the local proxy, name resolution) is there for them too.
  proxyInboundsRuntimeEnabled = proxyInboundsEnabled && proxyInboundsCfg.runtime.enable;
  # inbounds.manager: users' policies kept by a daemon; speed limits need root (nftables).
  proxyInboundsManagerCfg = proxyInboundsCfg.manager;
  proxyInboundsManagerEnabled = proxyInboundsEnabled && proxyInboundsManagerCfg.enable;
  proxyInboundsSpeedLimits =
    proxyInboundsManagerEnabled && proxyInboundsManagerCfg.speedLimits.enable && cfg.host.privileged;
  proxyInboundsRuntimeVias = lib.optionals proxyInboundsRuntimeEnabled (
    lib.unique ([ proxyInboundsCfg.routing.via ] ++ proxyInboundsCfg.runtime.vias ++ [ "block" ])
  );
  # Every exit a listener has or may get.
  proxyInboundsVias = map (ib: ib.via) proxyInbounds ++ proxyInboundsRuntimeVias;

  # inbounds.routing.serverSource: an address per inbound user (by XRay's email, the user's
  # name), which XRay sends that user's connections to this host from.
  proxyInboundsServerSource = proxyInboundsCfg.routing.serverSource;
  proxyInboundsSelfSources =
    let
      src = proxyInboundsServerSource;
      # The users XRay's listeners accept (by name, XRay's email): numbered by their order,
      # the rest after the highest order, by name.
      names = lib.unique (
        lib.concatMap (ib: map (user: user.name) ib.listener.users) (
          builtins.filter (ib: ib.listener.type != "amneziawg") proxyInbounds
        )
      );
      orderOf = name: proxyInboundsCfg.users.${name}.order;
      ordered = builtins.filter (name: orderOf name != null) names;
      highest = lib.foldl lib.max 0 (map orderOf ordered);
      numbered =
        map (name: {
          email = name;
          number = orderOf name;
        }) ordered
        ++ lib.imap1 (i: name: {
          email = name;
          number = highest + i;
        }) (lib.sort lib.lessThan (builtins.filter (name: orderOf name == null) names));
      octets =
        cidr:
        map lib.toInt (lib.take 4 (builtins.match "([0-9]+)\\.([0-9]+)\\.([0-9]+)\\.([0-9]+)/[0-9]+" cidr));
      v4Int = cidr: lib.foldl (acc: o: acc * 256 + o) 0 (octets cidr);
      v4String =
        n:
        lib.concatMapStringsSep "." (shift: toString (lib.mod (n / shift) 256)) [
          16777216
          65536
          256
          1
        ];
      v6Prefix = cidr: builtins.head (lib.splitString "/" cidr);
    in
    lib.optionals (src.ipv4 != null || src.ipv6 != null) (
      map (
        { email, number }:
        {
          inherit email number;
          id = toString number;
          ipv4 = if src.ipv4 == null then null else v4String (v4Int src.ipv4 + number);
          ipv6 =
            if src.ipv6 == null then null else "${v6Prefix src.ipv6}${lib.toLower (lib.toHexString number)}";
        }
      ) (lib.sort (a: b: a.number < b.number) numbered)
    );

  # .onion names from clients go to the local proxy, whose rule hands them to Tor, whatever
  # the listener's via. AmneziaWG listeners never pass XRay's routing.
  proxyInboundsRouteOnion =
    torRouteOnion
    && (
      lib.any (ib: ib.via != "block" && ib.listener.type != "amneziawg") proxyInbounds
      || proxyInboundsRuntimeEnabled
    );

  # Whether any listener or inbounds.routing.proxy exception relays through the local SOCKS
  # listener.
  proxyInboundsNeedLocalProxy =
    builtins.elem "proxy" proxyInboundsVias
    || proxyInboundsRouteOnion
    || lib.any (field: proxyInboundsCfg.routing.proxy.${field} != [ ]) [
      "domains"
      "ips"
      "geosites"
      "geoips"
    ];

  # Names pass unresolved unless XRay dials itself (a direct listener, or pure XRay).
  proxyInboundsResolveInSingBox = !pureXrayEnabled && !builtins.elem "direct" proxyInboundsVias;

  # sing-box looks a name up again even when XRay resolved it: guard there too, the private
  # ranges with blockPrivate, else this host's loopback still.
  proxyInboundsGuardPrivate = proxyInboundsEnabled && proxyInboundsNeedLocalProxy && !pureXrayEnabled;
  # This host's loopback and unspecified addresses (connecting to either reaches it). XRay
  # takes "::ffff:127.0.0.1" as 127.0.0.1 itself, and refuses an IPv4-mapped prefix.
  proxyInboundsLoopback = [
    "127.0.0.0/8"
    "::1/128"
    "0.0.0.0/32"
    "::/128"
  ];
  # sing-box needs the IPv4-mapped spellings too: a name like "::ffff:127.0.0.1" is a 16-byte
  # address the IPv4 prefixes don't match, yet it is dialed to 127.0.0.1.
  proxyInboundsLoopbackSingBox = proxyInboundsLoopback ++ [
    "::ffff:127.0.0.0/104"
    "::ffff:0.0.0.0/128"
  ];
  # The guard's resolved addresses are dialed in its order, so it follows WARP's preference.
  proxyInboundsGuardStrategy =
    if proxyCfg.dns.strategy == null && warpCfg.enable && warpCfg.asOutbound != null then
      warpCfg.domainStrategy
    else
      null;

  # Other vias name static outbounds, rendered into the inbound service's own config.
  proxyInboundViaTags = lib.unique (
    builtins.filter (via: !builtins.elem via builtinTags) proxyInboundsVias
  );
  # The pinned outbounds and every hop they chain through, which the inbound service renders
  # too. A hop that is not a static outbound (a subscription entry, warp) has no tag here.
  proxyInboundViaHops =
    tags:
    let
      hops = lib.unique (
        builtins.filter (hop: hop != null && !builtins.elem hop tags) (
          map (ob: ob.detour) (builtins.filter (ob: builtins.elem ob.tag tags) proxyCfg.outbounds)
        )
      );
    in
    if hops == [ ] then tags else proxyInboundViaHops (tags ++ hops);
  proxyInboundViaChain = proxyInboundViaHops proxyInboundViaTags;
  proxyInboundViaOutbounds = builtins.filter (
    ob: builtins.elem ob.tag proxyInboundViaChain
  ) proxyCfg.outbounds;

  # AmneziaWG listeners: the interface's TCP and UDP is diverted to a loopback XRay inbound,
  # one port per listener above the AmneziaWG outbound tunnels (awgTunnelBasePort).
  awgInboundBasePort = 18700;
  proxyInboundsAwg = lib.imap0 (
    index: ib:
    let
      awg = ib.listener.amneziaWg;
    in
    {
      inherit (ib) tag via;
      inherit (ib.listener) port;
      inherit (awg) mode subnet subnet6;
      interface = awg.interfaceName;
      internalPort = awgInboundBasePort + index;
      # Dual-stack when the clients have IPv6, so one inbound takes both families.
      internalListen = if awg.subnet6 != null then "::" else "127.0.0.1";
      stateFile = "${stateDir}/awg-inbounds/${ib.tag}/state.json";
    }
  ) (builtins.filter (ib: ib.listener.type == "amneziawg") proxyInbounds);

  # Listeners sing-box serves: each hands its users on to a loopback VLESS inbound of XRay's
  # (the listener's tag), one port per listener past the whitelist-bypass joiners' (18750 up).
  singBoxInboundTypes = [
    "anytls"
    "naive"
    "tuic"
    "shadowtls"
  ];
  singBoxInboundBasePort = 18850;
  singBoxInboundSlots = 50;
  proxyInboundsSingBox = lib.imap0 (index: ib: {
    inherit (ib) tag;
    inherit (ib.listener) type port;
    internalPort = singBoxInboundBasePort + index;
  }) (builtins.filter (ib: builtins.elem ib.listener.type singBoxInboundTypes) proxyInbounds);

  proxyInboundUdpTypes = [
    "amneziawg"
    "hysteria2"
    "shadowsocks"
    "socks"
    "tuic"
  ];
  proxyInboundPorts = lib.unique (map (ib: ib.listener.port) proxyInbounds);
  # Loopback listeners are fronted locally; their ports stay closed.
  proxyInboundsPublic = builtins.filter (
    ib:
    !(
      lib.hasPrefix "127." ib.listener.address
      || builtins.elem ib.listener.address [
        "::1"
        "localhost"
      ]
    )
  ) proxyInbounds;
  # QUIC listeners are UDP-only: hysteria2, and h3-only xhttp, which leaves the TCP port to a
  # web server.
  proxyInboundIsUdpOnly =
    l:
    l.type == "hysteria2"
    || l.type == "tuic"
    || l.type != null && l.transport.type == "xhttp" && l.tls.enable && l.tls.alpn == [ "h3" ];
  # What an onion service can carry: TCP to a listener XRay serves, with a known protocol.
  proxyInboundOnionCapable =
    ib:
    ib.listener.type != null
    && ib.listener.type != "amneziawg"
    && !builtins.elem ib.listener.type singBoxInboundTypes
    && !proxyInboundIsUdpOnly ib.listener;
  torOnionEnabled = torCfg.enable && torCfg.onionService.enable && proxyInboundsEnabled;
  torOnionInbounds =
    if !torOnionEnabled then
      [ ]
    else if torCfg.onionService.listeners == null then
      builtins.filter proxyInboundOnionCapable proxyInbounds
    else
      builtins.filter (ib: builtins.elem ib.tag torCfg.onionService.listeners) proxyInbounds;
  proxyInboundFirewallPorts = lib.unique (
    map (ib: ib.listener.port) (
      builtins.filter (
        ib: !proxyInboundIsUdpOnly ib.listener && ib.listener.type != "amneziawg"
      ) proxyInboundsPublic
    )
  );
  # inbounds.runtime.ports, both protocols: what a runtime listener serves is not known here.
  proxyInboundRuntimePorts = lib.optionals (proxyInboundsRuntimeEnabled) proxyInboundsCfg.runtime.ports;
  proxyInboundRuntimeSinglePorts = builtins.filter builtins.isInt proxyInboundRuntimePorts;
  proxyInboundRuntimePortRanges = map (
    range:
    let
      bounds = map lib.toInt (lib.splitString "-" range);
    in
    {
      from = builtins.elemAt bounds 0;
      to = builtins.elemAt bounds 1;
    }
  ) (builtins.filter builtins.isString proxyInboundRuntimePorts);
  # The ports of this host its inbounds' clients may reach on its own addresses: the ones
  # they dial and the public ones (rules/proxy-inbounds.nix fences the rest).
  proxyInboundsHostPorts = lib.unique (
    map (ib: if ib.listener.sharePort != null then ib.listener.sharePort else ib.listener.port) (
      # AmneziaWG is UDP to the interface, never relayed through XRay.
      builtins.filter (ib: ib.listener.type != "amneziawg") proxyInbounds
    )
    ++ lib.optionals proxyInboundsCfg.subscriptions.enable [
      80
      443
    ]
    ++ proxyInboundsCfg.serverPorts
    ++ proxyInboundRuntimePorts
  );
  # Every other port, as ranges { from, to }, for the backends' guard: their rules cannot
  # say "all but these".
  proxyInboundsHostClosedPorts =
    let
      open = builtins.sort (a: b: a.from < b.from) (
        map (
          p:
          if builtins.isInt p then
            {
              from = p;
              to = p;
            }
          else
            let
              bounds = map lib.toInt (lib.splitString "-" p);
            in
            {
              from = builtins.elemAt bounds 0;
              to = builtins.elemAt bounds 1;
            }
        ) proxyInboundsHostPorts
      );
      step = acc: r: {
        next = lib.max acc.next (r.to + 1);
        gaps =
          acc.gaps
          ++ lib.optional (r.from > acc.next) {
            from = acc.next;
            to = r.from - 1;
          };
      };
      swept = builtins.foldl' step {
        next = 1;
        gaps = [ ];
      } open;
    in
    swept.gaps
    ++ lib.optional (swept.next <= 65535) {
      from = swept.next;
      to = 65535;
    };
  # A raw-JSON listener could serve anything, so open both protocols for it.
  proxyInboundFirewallUdpPorts = lib.unique (
    map (ib: ib.listener.port) (
      builtins.filter (
        ib:
        ib.listener.type == null
        || builtins.elem ib.listener.type proxyInboundUdpTypes
        || proxyInboundIsUdpOnly ib.listener
      ) proxyInboundsPublic
    )
  );

  selectionMode = proxyCfg.selection;
  builtinTags = [
    "proxy"
    "direct"
    "block"
  ];
  outboundTags = map (ob: ob.tag) proxyCfg.outbounds;
  effectiveOutboundTags =
    outboundTags
    ++ lib.optional sshProxyOutboundEnabled sshProxyOutboundTag
    ++ lib.optionals warpOutboundEnabled (map (d: d.tag) warpDevices)
    ++ lib.optional torOutboundEnabled torOutboundTag
    ++ lib.optional mitmOutboundEnabled mitmOutboundTag
    ++ map (j: j.tag) whitelistBypassJoiners
    ++ map (ob: ob.tag) awgOutbounds;
  subscriptionTags = map (sub: sub.tag) proxyCfg.subscriptions;
  groupTags = builtins.attrNames proxyCfg.groups;
  # proxy-suite-outbound-groups moves failover groups, and "failover" selection, along. Runtime
  # groups can be failover too, so it runs with every Clash API; with nothing to watch it idles.
  outboundGroupsWatch = proxyEnabled && clashApiEnabled;
  # proxy-suite-clash-api: the Clash API for those in the groups, as their scopes allow; the
  # secret itself stays root's. With listener.auth alone, userControl.group only reads.
  clashBrokerEnabled =
    proxyEnabled
    && clashApiEnabled
    && cfg.host.privileged
    && (userControlEnabled || localProxy.authEnabled);
  clashBrokerGroups =
    if userControlEnabled then userControlGroupScopes else { ${userControlCfg.group} = [ ]; };

  hasStaticOutbounds = proxyCfg.outbounds != [ ];
  hasSubscriptions = proxyCfg.subscriptions != [ ];
  hasAvailableOutbounds =
    hasStaticOutbounds
    || hasSubscriptions
    || sshProxyOutboundEnabled
    || warpOutboundEnabled
    || torOutboundEnabled
    || whitelistBypassJoiners != [ ]
    || awgOutbounds != [ ];
  collapseNamedOutbounds = selectionMode == "first";
  # Always on with sing-box: `proxy-ctl proxy outbounds test` needs it in every selection mode.
  clashApiEnabled = singBoxEnabled;
  # debug.logLevel, in each backend's words.
  singBoxLogLevel = cfg.debug.logLevel;
  xrayLogLevel =
    {
      warn = "warning";
      info = "info";
      debug = "debug";
      trace = "debug";
    }
    .${cfg.debug.logLevel};
  connectionLogEnabled = cfg.enable && clashApiEnabled && cfg.debug.connectionLog.enable;
  # proxy.xray.xhttpXmux, as a jq step over one XRay outbound: an XHTTP one whose link set no
  # xmux takes it. JSON is a jq literal.
  xhttpXmuxJq = lib.optionalString (xrayCfg.xhttpXmux != null) ''
    | if .streamSettings.network? == "xhttp" and ((.streamSettings.xhttpSettings.extra.xmux? // {}) == {})
      then .streamSettings.xhttpSettings.extra.xmux = ${builtins.toJSON xrayCfg.xhttpXmux}
      else . end'';
  perAppZapretEnabled = perAppZapretCfg.enable;
  # The global units each per-app backend steps aside for (constants.refuseUnderGlobal), as
  # systemctl patterns: they stop it as they start, and the standby unit waits them out.
  perAppGlobalModes = {
    "proxy-suite-per-app-tun" = [ ];
    "proxy-suite-per-app-tproxy" = [
      "proxy-suite-tproxy.service"
      "proxy-suite-tun.service"
    ];
    "proxy-suite-per-app-zapret" = [
      "proxy-suite-tproxy.service"
      "proxy-suite-tun.service"
    ]
    ++ map (name: "proxy-suite-awg-${name}.service") (
      builtins.attrNames (lib.filterAttrs (_: profile: profile.asOutbound == null) cfg.amneziaWg.profiles)
    )
    ++ lib.optional awgRuntimeGlobal "proxy-suite-awg@*.service";
  };
  # Every byte UTF-8 text holds, as a one-byte string, to its two hex digits. Nix has no
  # byte values (lib's charToInt knows printable ASCII only): each byte is cut out of a code
  # point a JSON escape spells, a continuation byte (0x80-0xBF) out of U+0080-U+00BF, a lead
  # byte out of the first code point it starts (U+0080, U+0800, U+10000 at the least).
  utf8ByteHex =
    let
      # Past U+FFFF, JSON spells a code point as a surrogate pair.
      escape =
        cp:
        if cp < 65536 then
          "\\u${lib.fixedWidthString 4 "0" (lib.toHexString cp)}"
        else
          escape (55296 + (cp - 65536) / 1024) + escape (56320 + lib.mod (cp - 65536) 1024);
      # `count` bytes from `first`, each at `offset` in the UTF-8 of `codePoint i`.
      bytes =
        first: count: offset: codePoint:
        lib.genList (i: {
          name = builtins.substring offset 1 (builtins.fromJSON ''"${escape (codePoint i)}"'');
          value = lib.fixedWidthString 2 "0" (lib.toLower (lib.toHexString (first + i)));
        }) count;
    in
    builtins.listToAttrs (
      bytes 1 127 0 (i: 1 + i)
      ++ bytes 128 64 1 (i: 128 + i)
      ++ bytes 194 30 0 (i: (2 + i) * 64)
      ++ bytes 224 16 0 (i: lib.max 2048 (i * 4096))
      ++ bytes 240 5 0 (i: lib.max 65536 (i * 262144))
    );
  # A tag as proxy-ctl names its via units: in hex, as Python's str.encode().hex(). One that
  # is no UTF-8 is no tag proxy-ctl could start a unit for: it gets a name all the same.
  hexOf =
    s:
    let
      chars = lib.stringToCharacters s;
    in
    if lib.all (c: utf8ByteHex ? ${c}) chars then
      lib.concatMapStrings (c: utf8ByteHex.${c}) chars
    else
      builtins.hashString "sha256" s;
  # What `proxy-ctl apps run` starts for a declared profile (_run_via, cmd_apps_run), null for
  # nothing of its own (direct, proxychains): `units`, in order, without ".service"; `modes`,
  # the global units they step aside for; `key`, the via instance, if any.
  perAppProfileUnits =
    profile:
    let
      target = perAppViaTarget profile.outbound;
      hex = hexOf target.name;
      viaProfile =
        target.kind != "outbound"
        && perAppViaProfiles
        && (target.kind == "awg" || awgGlobalProfiles ? ${target.name});
      viaInterface = !viaProfile && builtins.any (ob: ob.tag == target.name) perAppViaInterfaceOutbounds;
      backend = "proxy-suite-per-app-${profile.route}";
    in
    if profile.outbound == null then
      if perAppGlobalModes ? ${backend} then
        {
          key = null;
          units = [ backend ];
          modes = perAppGlobalModes.${backend};
        }
      else
        null
    else if viaProfile then
      {
        key = "app-${hex}";
        # The profile brought up for the apps alone, then the via unit on its slot.
        units = [
          "proxy-suite-awg-app@${target.name}"
          "proxy-suite-per-app-via@app-${hex}"
        ];
        modes = [
          "proxy-suite-awg-${target.name}.service"
        ]
        ++ lib.optional awgRuntimeGlobal "proxy-suite-awg@${target.name}.service";
      }
    else if viaInterface then
      {
        key = "awg-${hex}";
        units = [ "proxy-suite-per-app-via@awg-${hex}" ];
        modes = [ ];
      }
    else
      {
        key = "${profile.route}-${hex}";
        units = [ "proxy-suite-per-app-via-${profile.route}@${hex}" ];
        modes = perAppGlobalModes."proxy-suite-per-app-tproxy";
      };
  # What is kept running between apps (perAppRouting.<route>.keepRunning and
  # perAppRouting.profiles.*.keepRunning), as perAppProfileUnits gives it; the standby unit
  # (service/units.nix) starts it.
  perAppKeepRunning = lib.unique (
    lib.concatMap
      (
        route:
        lib.optional
          (
            cfg.perAppRouting.${route}.enable
            && cfg.perAppRouting.${route}.keepRunning
            && (route == "zapret" || proxyEnabled)
          )
          (perAppProfileUnits {
            inherit route;
            outbound = null;
          })
      )
      [
        "tun"
        "tproxy"
        "zapret"
      ]
    ++ builtins.filter (entry: entry != null) (
      map perAppProfileUnits (builtins.filter (profile: profile.keepRunning) cfg.perAppRouting.profiles)
    )
  );
  # The via instances kept: no last app's exit stops them, and no pin is taken back from them.
  perAppKeptViaKeys = lib.filter (key: key != null) (map (entry: entry.key) perAppKeepRunning);
  # The global modes whose stop brings something kept back (constants.withPerAppStandby).
  perAppStandbyGlobalModes = lib.unique (lib.concatMap (entry: entry.modes) perAppKeepRunning);
  # The system-wide instance; per-app zapret runs its own.
  zapretGlobalEnabled = zapretCfg.enable && zapretCfg.global.enable;
  zapretCutoffEnabled =
    zapretEngine == "zapret2" && zapretCfg.enable && zapretCfg.zapret2.cutoff.enable;
  # The cut-off networks no whitelisted name fixes go through the proxy outbound.
  zapretCutoffProxyFallback =
    zapretCutoffEnabled && zapretCfg.zapret2.cutoff.proxyFallback && hasAvailableOutbounds;
  # directSync for what zapret2 pins and learns at runtime: a rule-set the proxy reloads.
  # The fixed lists go in with the routing rules (rules-zapret-direct.nix).
  zapret2DirectSync = zapretEngine == "zapret2" && zapretGlobalEnabled && zapretCfg.directSync.enable;
  # zapret2 without ipv6 queues IPv4 alone: what its direct list sends past the proxy over
  # IPv6 would meet the DPI untouched.
  zapret2DirectIpv4Only = zapret2DirectSync && !zapretCfg.zapret2.ipv6 && hasAvailableOutbounds;
  # What zapret2 cannot fix (detect.lua's verdicts) goes through the proxy outbound.
  zapret2ProxyFallback =
    zapretEngine == "zapret2"
    && zapretGlobalEnabled
    && zapretCfg.zapret2.proxyFallback
    && hasAvailableOutbounds;
  userControlEnabled = userControlCfg.enable;
  # Whether userControl.group, which owns proxy-suite's files, holds a scope; no scopes
  # listed means all of them. The groups in userControl.groups get theirs through ACLs.
  userControlAllows =
    scope:
    userControlEnabled && (userControlCfg.scopes == [ ] || builtins.elem scope userControlCfg.scopes);
  # Every group and what it may do, "none listed" spelled out as every scope.
  userControlGroupScopes = lib.optionalAttrs userControlEnabled (
    lib.mapAttrs (_: scopes: if scopes == [ ] then import ./options/user-control-scopes.nix else scopes)
      (
        lib.mapAttrs (_: g: g.scopes) userControlCfg.groups
        // {
          ${userControlCfg.group} = userControlCfg.scopes;
        }
      )
  );
  # The groups in userControl.groups that hold a scope.
  userControlExtraGroupsFor =
    scope:
    builtins.filter (g: g != userControlCfg.group && builtins.elem scope userControlGroupScopes.${g}) (
      builtins.attrNames userControlGroupScopes
    );
  # Whether any group holds it.
  userControlAnyAllows = scope: userControlAllows scope || userControlExtraGroupsFor scope != [ ];
  userControlExtraGroups = lib.optionals userControlEnabled (
    builtins.attrNames userControlCfg.groups
  );
  managerFlag = lib.optionalString (cfg.host.serviceManager == "systemd-user") " --user";
  resolvedUpstreams = "/run/systemd/resolve/resolv.conf";
  constants = {
    inherit stateDir runtimeDir;
    inherit (cfg.host) privileged serviceManager;

    # proxy-suite's tables that are up, included by a NixOS firewall's ruleset (hosts/nixos.nix)
    # so a reload that flushes it puts them back in the same transaction.
    persistedNftDir = "${runtimeDir}/proxy-suite-nft";
    # A bit TProxy's table sets on forwarded packets while it is up, which the kill switch's
    # forward chain lets past (nftables.nix): no ip rule or other mark here uses it.
    killSwitchForwardMark = 16777216; # 0x1000000

    # Cloud instance metadata endpoints (AWS and most others, ECS, Tencent, Alibaba, Azure's
    # WireServer, OCI; IPv6 for AWS, GCP, OCI): this host's alone, not its daemons'.
    cloudMetadata = {
      ipv4 = [
        "169.254.169.254"
        "169.254.170.2"
        "169.254.0.23"
        "100.100.100.200"
        "168.63.129.16"
        "192.0.0.192"
      ];
      ipv6 = [
        "fd00:ec2::254"
        "fd20:ce::254"
        "fd00:c1::a9fe:a9fe"
      ];
    };

    # Daemons (sing-box, XRay, the WARP tunnel, OpenSSH, tg-ws-proxy, wgcf) run as this
    # user. Its group is not the userControl group: backend configs hold credentials. Start
    # scripts still read secrets and program routing as root, then exec the daemon through
    # runAsServiceUser with only the capabilities it needs.
    # On a rootless host everything already runs as the user: no service user, and
    # nothing to hand files over to it.
    serviceUser = "proxy-suite-daemon";
    # Tor's own user, apart from the other daemons and their credentials.
    torUser = "proxy-suite-tor";
    # mitmproxy's own user, which alone reads its CA's key and what it decrypts. Not among
    # ownTrafficUsers: with the proxy it dials loopback only, and without, it is to follow
    # the host's routes as any program does.
    mitmUser = "proxy-suite-mitm";
    # Whose traffic is proxy-suite's own, kept out of TUN and TProxy and past the kill switch.
    # Not Tor's through the local proxy: whatever else it dialled would leave by the uplink.
    ownTrafficUsers = [
      "proxy-suite-daemon"
    ]
    ++ lib.optional (
      cfg.host.privileged && torCfg.enable && torCfg.upstream != "proxy"
    ) "proxy-suite-tor";
    ownTrafficUsersNft = "{ ${
      lib.concatMapStringsSep ", " (u: ''"${u}"'') constants.ownTrafficUsers
    } }";
    # Those, and a sshProxy.serviceUser of the host's own, which proxy-suite does not make:
    # OpenSSH dials its server as it. TUN, TProxy and the kill switch let them all past.
    bypassUsers =
      constants.ownTrafficUsers
      ++ lib.optional (
        sshProxyUnitEnabled
        && sshProxyCfg.serviceUser != null
        && sshProxyCfg.serviceUser != constants.serviceUser
      ) sshProxyCfg.serviceUser;
    bypassUsersNft = "{ ${lib.concatMapStringsSep ", " (u: ''"${u}"'') constants.bypassUsers} }";
    # Shell text that only matters when the services run as root.
    ifPrivileged = lib.optionalString cfg.host.privileged;
    # The commands scripts manage units and read their logs with: the units live in the
    # user's manager on a home-manager host, and in proxy-suitectl on nix-on-droid.
    systemctl = cfg.host.systemctl + managerFlag;
    journalctl = cfg.host.journalctl + managerFlag;
    runAsServiceUser =
      pkgs: caps:
      let
        keep = lib.concatMapStrings (cap: ",+${cap}") caps;
      in
      lib.optionalString cfg.host.privileged (
        "${pkgs.util-linux}/bin/setpriv --reuid=proxy-suite-daemon --regid=proxy-suite-daemon --clear-groups"
        + " --inh-caps=-all${keep} --ambient-caps=-all${keep} --bounding-set=-all${keep} --no-new-privs --"
      );
    # A per-app unit refuses to start under a global mode carrying the same traffic (not
    # Conflicts=, which would let perApp members stop the global one). `patterns`: systemctl's.
    refuseUnderGlobal =
      pkgs: patterns:
      "+${pkgs.writeShellScript "proxy-suite-per-app" ''
        set -uo pipefail
        (( $# )) || exit 0
        active=$(${cfg.host.systemctl}${managerFlag} list-units --plain --no-legend --state=active,activating,reloading "$@" \
          | ${pkgs.gawk}/bin/awk 'NR == 1 { print $1 }')
        if [[ -n $active ]]; then
          echo "proxy-suite: $active carries this traffic already: per-app routing stays down" >&2
          exit 1
        fi
      ''} ${lib.concatStringsSep " " patterns}";
    # Cloud metadata is no destination for proxy-suite's daemons (check_server only checks
    # literal addresses); lookups pass, GCP's resolver being one. "-": no nf_tables, no guard.
    daemonMetadataGuard =
      pkgs:
      if cfg.host.privileged then
        "-+${pkgs.nftables}/bin/nft -f ${pkgs.writeText "proxy-suite-routing" ''
          table inet proxy_suite_daemon_guard
          delete table inet proxy_suite_daemon_guard
          table inet proxy_suite_daemon_guard {
              chain output {
                  type filter hook output priority filter; policy accept;
                  ${lib.optionalString (hopPorts != [ ]) ''
                    # The hops: new connections only (no reply carries their port as its
                    # destination), from proxy-suite-daemon or root alone.
                    oifname "lo" tcp dport { ${
                      lib.concatMapStringsSep ", " toString hopPorts
                    } } ct state new meta skuid != { 0, "proxy-suite-daemon" } reject with tcp reset
                  ''}
                  meta skuid ${constants.ownTrafficUsersNft} ip daddr { ${lib.concatStringsSep ", " constants.cloudMetadata.ipv4} } th dport != 53 reject with icmpx admin-prohibited
                  meta skuid ${constants.ownTrafficUsersNft} ip6 daddr { ${lib.concatStringsSep ", " constants.cloudMetadata.ipv6} } th dport != 53 reject with icmpx admin-prohibited
              }
          }
        ''}"
      else
        null;
    # The login of the loopback hops that take one: drawn once per boot by whatever starts
    # first, so a restarted tunnel keeps the one the backend dials with.
    hopUser = "hop";
    hopLoginFile = "${runtimeDir}/proxy-suite-hop-login";
    ensureHopLogin =
      pkgs:
      pkgs.writeShellScript "proxy-suite-hop-login" ''
        set -euo pipefail
        f=${lib.escapeShellArg "${runtimeDir}/proxy-suite-hop-login"}
        [ -s "$f" ] && exit 0
        ${pkgs.coreutils}/bin/mkdir -p "$(${pkgs.coreutils}/bin/dirname "$f")"
        umask 077
        tmp=$(${pkgs.coreutils}/bin/mktemp "$f.XXXXXX")
        ${pkgs.coreutils}/bin/od -An -tx1 -N16 /dev/urandom | ${pkgs.coreutils}/bin/tr -d ' \n' > "$tmp"
        ${lib.optionalString cfg.host.privileged ''
          ${pkgs.coreutils}/bin/chgrp proxy-suite-daemon "$tmp"
          ${pkgs.coreutils}/bin/chmod 0640 "$tmp"
        ''}
        # A hard link fails where the name is taken: the first to get there wins, the rest
        # read what it drew.
        ${pkgs.coreutils}/bin/ln "$tmp" "$f" 2>/dev/null || true
        ${pkgs.coreutils}/bin/rm -f "$tmp"
      '';
    # mitm.udp's tunnel keys, drawn the first time either end starts, as the hop login is:
    # {server_key, client_key} as mitmproxy's wireguard.json takes them, and their public
    # halves for the backend's endpoint. Root's alone; each end is handed what it needs.
    ensureMitmWireguardKeys =
      pkgs:
      pkgs.writeShellScript "proxy-suite-mitm-wireguard-keys" ''
        set -euo pipefail
        f=${lib.escapeShellArg mitmCfg.wireguardKeysFile}
        [ -s "$f" ] && [ ! -L "$f" ] && exit 0
        # Only what is no key file: keys the other end linked in meanwhile stay, and the
        # `ln` below then leaves them be.
        if [ -L "$f" ] || { [ -e "$f" ] && [ ! -s "$f" ]; }; then
          ${pkgs.coreutils}/bin/rm -f -- "$f"
        fi
        ${pkgs.coreutils}/bin/mkdir -p "$(${pkgs.coreutils}/bin/dirname "$f")"
        umask 077
        wg=${pkgs.wireguard-tools}/bin/wg
        server=$("$wg" genkey)
        client=$("$wg" genkey)
        tmp=$(${pkgs.coreutils}/bin/mktemp "$f.XXXXXX")
        # By the environment, root's to read: argv is public.
        SERVER_KEY=$server CLIENT_KEY=$client \
          SERVER_PUBLIC=$(printf '%s' "$server" | "$wg" pubkey) \
          CLIENT_PUBLIC=$(printf '%s' "$client" | "$wg" pubkey) \
          ${pkgs.jq}/bin/jq -n '{server_key: $ENV.SERVER_KEY, client_key: $ENV.CLIENT_KEY,
            server_public: $ENV.SERVER_PUBLIC, client_public: $ENV.CLIENT_PUBLIC}' > "$tmp"
        ${pkgs.coreutils}/bin/ln "$tmp" "$f" 2>/dev/null || true
        ${pkgs.coreutils}/bin/rm -f "$tmp"
      '';
    # One at a time: a unit this host does not have would fail the rest of one call.
    stopPerAppUnits =
      pkgs: patterns:
      "-+${pkgs.writeShellScript "proxy-suite-per-app" ''
        for unit in "$@"; do
          ${cfg.host.systemctl}${managerFlag} stop -- "$unit" 2>/dev/null || true
        done
      ''} ${lib.concatStringsSep " " patterns}";
    # A global mode's ExecStopPost (null: none), and after it, if needed, what brings back
    # the per-app backends kept running (perAppKeepRunning) that it stopped. `unit`: its
    # perAppGlobalModes pattern; a template's, "<name>@*.service", stands for its instances.
    # --no-block: the standby unit waits for this stop (After=).
    withPerAppStandby =
      unit: stopPost:
      if
        builtins.any (
          mode:
          mode == unit
          || (lib.hasSuffix "@*.service" unit && lib.hasPrefix (lib.removeSuffix "*.service" unit) mode)
        ) perAppStandbyGlobalModes
      then
        lib.optionals (stopPost != null) (lib.toList stopPost)
        ++ [ "-+${cfg.host.systemctl}${managerFlag} start --no-block proxy-suite-per-app-standby.service" ]
      else
        stopPost;
    # The same for a unit that needs no root at all; "+" ExecStartPre/ExecStopPost
    # commands still run privileged.
    unprivilegedServiceConfig =
      caps:
      let
        systemdCaps = map (cap: "CAP_${lib.toUpper cap}") caps;
      in
      lib.optionalAttrs cfg.host.privileged {
        User = "proxy-suite-daemon";
        Group = "proxy-suite-daemon";
        AmbientCapabilities = systemdCaps;
        CapabilityBoundingSet = systemdCaps;
        NoNewPrivileges = true;
        PrivateTmp = true;
        ProtectSystem = "full";
        ProtectHome = true;
        ProtectKernelModules = true;
        ProtectKernelLogs = true;
        ProtectControlGroups = true;
        RestrictSUIDSGID = true;
        LockPersonality = true;
      };
    # A direct fetch's lookups past the kill switch, which rejects resolved's and nscd's own
    # queries with no tunnel up: glibc asks resolved's upstreams itself, if it lists any.
    ownLookups =
      pkgs:
      pkgs.writeShellScript "proxy-suite-own-lookups" ''
        if ${pkgs.gnugrep}/bin/grep -qs '^nameserver' ${resolvedUpstreams}; then
          if [ -S /run/nscd/socket ]; then ${pkgs.util-linux}/bin/mount --bind /dev/null /run/nscd/socket || true; fi
          ${pkgs.util-linux}/bin/mount --bind ${resolvedUpstreams} /etc/resolv.conf || true
        fi
        exec "$@"
      '';
    killSwitchOwnLookups =
      pkgs:
      let
        copy = "${runtimeDir}/proxy-suite-own-lookups.conf";
      in
      lib.optionalAttrs killSwitchEnabled {
        ExecStartPre = [
          "+${pkgs.writeShellScript "proxy-suite-own-lookups" ''
            if ${pkgs.gnugrep}/bin/grep -qs '^nameserver' ${resolvedUpstreams}; then
              ${pkgs.coreutils}/bin/install -m 0644 ${resolvedUpstreams} ${copy}.$$ && ${pkgs.coreutils}/bin/mv -f ${copy}.$$ ${copy}
            else
              ${pkgs.coreutils}/bin/rm -f ${copy}
            fi
          ''}"
        ];
        BindReadOnlyPaths = [ "-${copy}:/etc/resolv.conf" ];
        InaccessiblePaths = [ "-/run/nscd" ];
      };
    # For a unit that stays root but works in a directory the userControl group writes to:
    # the file system read-only but for its own State-, Runtime- and private Tmp
    # directories, so a symlink the group plants there leads root's writes nowhere else.
    # (No ProtectKernelModules: preStarts modprobe.)
    rootInSharedDirConfig = lib.optionalAttrs cfg.host.privileged {
      ProtectSystem = "strict";
      ProtectHome = true;
      PrivateTmp = true;
      PrivateDevices = true;
      ProtectKernelTunables = true;
      ProtectKernelLogs = true;
      ProtectControlGroups = true;
      ProtectClock = true;
    };
    # POSIX ACLs for the groups in userControl.groups, which cannot own a file the way
    # userControl.group does. Shell text, for root.
    # grantFileAcl: after a file's chmod (which sets the ACL mask), `perm` for each group.
    grantFileAcl =
      pkgs: path: groups: perm:
      lib.optionalString (cfg.host.privileged && groups != [ ]) ''
        ${pkgs.acl}/bin/setfacl -m ${lib.concatMapStringsSep "," (g: "g:${g}:${perm}") groups} -- ${path}
      '';
    # grantDirAcl: a directory and all in it, for each group, and what is made in it later
    # (default entries). What was granted before is taken away first, so a group dropped
    # from the configuration loses access; -b keeps each file's effective bits. Nothing for
    # a directory not there yet. -P: never through a symlink a member left in it; a unit
    # running it keeps the rest of the file system read-only as well.
    # -n: each file keeps its mask, its group bits, so a group gets no more than the
    # file's own group would: nothing of a 0600 key. Recalculated, the mask would take
    # `perm` whole.
    grantDirAcl =
      pkgs: path: groups: perm:
      lib.optionalString cfg.host.privileged ''
        if [ -d ${path} ]; then
          ${pkgs.acl}/bin/setfacl -R -P -b -- ${path}
          ${lib.optionalString (groups != [ ]) ''
            ${pkgs.acl}/bin/setfacl -R -P -n -m ${
              lib.concatMapStringsSep "," (g: "g:${g}:${perm},d:g:${g}:${perm}") groups
            } -- ${path}
          ''}
        fi
      '';
    # Socket marks and IP_TRANSPARENT, TUN and auto_redirect, listeners below 1024, ICMP.
    backendCaps = [
      "net_admin"
      "net_bind_service"
      "net_raw"
    ];

    zapret2StateDir = "${stateDir}/zapret2";
    # The running global instance's strategy map, which proxy-ctl names state.tsv's rows by.
    zapret2StrategiesFile = "${runtimeDir}/proxy-suite-zapret/strategies.json";
    # Not under zapret2/, which the zapret scope's group writes to: root works here by
    # fixed names (the group asks for probes in requests/).
    zapret2CutoffDir = "${stateDir}/zapret2-cutoff";
    # The same for the rule-set of zapret2's runtime hosts: what is in it skips the proxy.
    zapret2DirectDir = "${stateDir}/zapret2-direct";
    # Conntrack bit on the cutoff probe's own connections, which zapret2 leaves alone.
    zapret2CutoffProbeCtMark = 33554432; # 0x2000000

    # NFQUEUE of the global zapret instance, per engine. Both are the engine's own
    # default, which proxy-suite never overrides; the per-app instance opens a
    # second queue and must not land on this one.
    zapretGlobalQnum = {
      zapret-discord-youtube = 200;
      zapret2 = 300;
    };

    # Root's alone to write: state.json, and rules/ for sing-box. The autoProxy scope's
    # group reads it; what members ask of the prober goes to the spool instead.
    autoProxyStateDir = "${stateDir}/autoproxy";
    # `proxy-ctl proxy auto learn|forget|relearn|clear`: a file per request, in a sticky
    # directory, so no member takes away or rewrites another's. Root reads and removes them.
    autoProxySpoolDir = "${stateDir}/autoproxy-requests";

    # Runtime outbound control. The spool dirs hold one proxy URL per file and are
    # group-writable when userControl is on, so proxy-ctl edits them without sudo;
    # the pin outlives a reboot, unlike the per-boot route-mode override.
    pinnedOutboundFile = "${stateDir}/pinned-outbound";
    runtimeOutboundsDir = "${stateDir}/outbounds.d";
    runtimeSubscriptionsDir = "${stateDir}/subscriptions.d";
    # inbounds.runtime: users/<name>.json and listeners/<tag>.json (scripts/inbound_runtime.py).
    runtimeInboundsDir = "${stateDir}/inbounds.d";
    # Its lock, made by root outside the spool, where no member can swap it.
    runtimeInboundsLock = "${runtimeDir}/proxy-suite-inbounds-runtime.lock";
    # Per-app profiles added with `proxy-ctl apps add`: <name>.json, next to the declared ones.
    runtimeAppsDir = "${stateDir}/apps.d";
    # Routing rules added with `proxy-ctl proxy rules`: rules.json, written by the routing
    # scope's groups. Root renders it into routingRulesDir (routing-runtime.nix), which the
    # backends read: rules.json checked, and a rule set per rule that sing-box reloads.
    runtimeRoutingDir = "${stateDir}/routing.d";
    routingRulesDir = "${stateDir}/routing";
    # Shell function for the scripts that read those spools as root. $1 a file: in a spool,
    # a regular file only, and never through a symlink, which would hand over any file root
    # can read (a share link or an error message then shows it), nor a FIFO, which would
    # hang the start. Declared files elsewhere (a sops symlink, say) are read as they are.
    readSourceFunction = pkgs: ''
      _proxy_suite_read_source() {
        case "$1" in
          ${stateDir}/outbounds.d/* | ${stateDir}/subscriptions.d/*)
            if [ ! -f "$1" ] || [ -L "$1" ]; then
              echo "proxy-suite: $1 is not a regular file" >&2
              return 1
            fi
            # A MiB at most: an entry is a URL or one outbound, and the start script holds
            # what it reads in shell variables.
            ${pkgs.coreutils}/bin/dd if="$1" iflag=nofollow,nonblock,fullblock bs=1M count=1 status=none
            ;;
          *) ${pkgs.coreutils}/bin/cat -- "$1" ;;
        esac
      }
    '';
    # Written by every backend start script; proxy-ctl reads the socks copy.
    outboundInventoryFile = "${runtimeDir}/proxy-suite-socks/outbounds.json";
    clashBrokerSocket = "${runtimeDir}/proxy-suite-clash/api.sock";

    inboundStatsApiSocket = "${runtimeDir}/proxy-suite-inbounds/api/stats.sock";
    # Mark and table sending the AmneziaWG listeners' diverted packets to the local stack,
    # clear of proxy.tproxy's and perAppRouting's (asserted).
    awgInboundFwmark = 20;
    awgInboundRouteTable = 103;
    awgInboundRulePriority = 8990;
    # A global AmneziaWG profile's own packets carry this mark (awg-quick's default table,
    # pinned so the kill switch knows it), and its unit runs with this group, whose lookups
    # (an Endpoint's name) get past the kill switch.
    awgGlobalFwmark = 51820;
    awgGlobalGroup = "proxy-suite-awg";
    # awg-quick adds a global profile's rules with no pref, which the kernel puts ahead of
    # every other rule: moved behind all of these (the IPv6 fallback's with them), at prefs no
    # rule added without one gets (those count down from 32765, or below 8986 once any of these
    # is in), so deleting by pref finds only them. suppress_prefixlength first.
    awgGlobalSuppressRulePriority = 30000;
    awgGlobalRulePriority = 30001;
    # An "interface" AmneziaWG outbound's table (the base plus its index) and the rule
    # sending sockets bound to the interface there, clear of the tables above.
    awgOutboundRouteTableBase = 110;
    awgOutboundRulePriority = 8991;
    # A global AmneziaWG profile's rules keeping the host's UDP services on the main table.
    awgServerUdpRulePriority = 8989;
    # Apps run `--via` an "interface" AmneziaWG outbound: their mark (the base plus its
    # index) sends them to its table, ahead of every other rule here (the XRay TUN's from
    # 8992, sing-box's at tunAutoRouteRulePriority) and awg-quick's; the next rule turns
    # them away while that table has no route.
    awgPerAppFwmarkBase = 23040;
    awgPerAppRulePriority = 8986;
    awgPerAppUnreachablePriority = 8987;
    # Their lookups go to a forwarder on loopback (scripts/per_app_dns.py), one port each,
    # above the WARP devices' tunnels (18900 up, two each).
    awgPerAppDnsBasePort = 19100;
    # Global profiles and outbounds added with proxy-ctl: <name>.conf here, and
    # <tag>.awg with <tag>.port in runtimeOutboundsDir.
    runtimeAwgDir = "${stateDir}/amneziawg.d";
    # Loopback SOCKS listeners of the runtime AmneziaWG outbounds, one per slot.
    awgRuntimeTunnelBasePort = 18800;
    awgRuntimeTunnelSlots = 32;
    # Runtime "interface" outbounds: slot n in <tag>.iface is interface psawgr<n>, with the
    # table, per-app mark and per-app DNS port at these bases plus n, clear of the declared
    # outbounds' (asserted).
    awgRuntimeIfacePrefix = "psawgr";
    awgRuntimeIfaceSlots = 16;
    awgRuntimeIfaceTableBase = 150;
    awgRuntimeIfacePerAppFwmarkBase = 23040 + 64;
    awgRuntimeIfaceDnsBasePort = 19100 + 40;
    # Global profiles apps run through (proxy-suite-awg-app@): slot n is interface psawga<n>,
    # with the table, per-app mark and DNS port at these bases plus n.
    awgAppIfacePrefix = "psawga";
    awgAppSlots = 8;
    awgAppTableBase = 210;
    awgAppPerAppFwmarkBase = 23232;
    awgAppDnsBasePort = 19190;
    # Pin slots: slot n of per-app TProxy is the backend's listener at the port base plus n,
    # its mark and table at those bases plus n; one of per-app TUN is the source its packets
    # are SNATed to as they enter the TUN, by its own mark and table. Each is a selector
    # proxy-suite-pin-<route>-<n>, switched through the Clash API (the per-app TUN backend's
    # own).
    perAppPinRulePriority = 8988;
    perAppPinTproxyFwmarkBase = 23168;
    perAppPinTunFwmarkBase = 23200;
    perAppPinTproxyTableBase = 170;
    perAppPinTunTableBase = 190;
    perAppPinTproxyPortBase = 19160;
    perAppPinTunSource = slot: {
      ipv4 = "172.20.1.${toString (slot + 2)}";
      ipv6 = "fd66:21::${lib.toLower (lib.toHexString (slot + 2))}";
    };
    perAppTunClashApiPort = 19180;
    # The global TUN backend's, for debug.connectionLog alone.
    globalTunClashApiPort = 19181;
    # The DNS forwarders of per-app TUN and TProxy apps (proxy-suite-per-app-<route>-dns): the
    # route's at the base, pin slot n's at base + 1 + n; they ask perAppDnsUpstream with its mark.
    perAppTproxyDnsBasePort = 19200;
    perAppTunDnsBasePort = 19220;
    # TEST-NET-1: no real resolver, and in none of the ranges the routes leave alone.
    perAppDnsUpstream = "192.0.2.53";
    # sing-box's fake IP caches, one per TUN config; the start script hands it to the backend.
    fakeIpCacheDir = "${stateDir}/fakeip";
    # Downloaded proxy.routing.ruleSets, one file each, written by the service user.
    ruleSetsDir = "${stateDir}/rulesets";
    # Autonomous systems' address lists, asn-<n>.json, written by the service user (asn.nix).
    asnDir = "${stateDir}/asn";
    # Loopback listener behind the selector `proxy-ctl proxy outbounds test` switches.
    outboundTestPort = 18537;
    inboundStatsFile = "${stateDir}/inbound-stats.json";
    # inbounds.manager: its policy and state files (root's), its sockets, and its nftables
    # table (scripts/inbound_netfilter.py). The exits' sockopt.mark when speed limits are on:
    # the XRay patch's flag (0x40000000) and the base users' levels are added to (0x04000000).
    inboundsManagerDir = "${stateDir}/inbounds-manager";
    inboundsManagerRuntimeDir = "${runtimeDir}/proxy-suite-inbounds-manager";
    inboundsManagerApiSocket = "${runtimeDir}/proxy-suite-inbounds-manager/api.sock";
    inboundsManagerSubSocket = "${runtimeDir}/proxy-suite-inbounds-manager/sub.sock";
    inboundLimitsTable = "proxy_suite_inbound_limits";
    inboundExitMark = 1140850688;
    # Written by proxy-suite-tor as it starts, before it reaches the network.
    torOnionHostnameFile = "${stateDir}/tor/onion/hostname";
    # proxy-ctl tor status|newnym.
    torControlSocket = "${runtimeDir}/proxy-suite-tor/control/socket";
    # Written by proxy-suite-mitm before mitmproxy starts: the CA's certificate, the
    # system's CAs with it, its key's hash (for Chromium) and its copy under Android's name.
    mitmCaFile = "${mitmCfg.publicDir}/ca.pem";
    mitmCaBundle = "${mitmCfg.publicDir}/ca-bundle.pem";
    mitmCaSpkiFile = "${mitmCfg.publicDir}/ca-spki";
    mitmCaAndroidDir = "${mitmCfg.publicDir}/android";
    # mitmweb's password, for `proxy-ctl mitm web`: root's, and the mitm scope's.
    mitmWebPasswordFile = "${runtimeDir}/proxy-suite-mitm-web-password";
    mitmSettingsFile = "${mitmCfg.settingsDir}/settings.json";
    # mitm.interfaces: the mark on what is diverted to the backend, and the table that
    # delivers it there. Clear of the per-app ranges from 23040 and the tables from 100.
    mitmDivertFwmark = 23296;
    mitmDivertRouteTable = 104;
    mitmDivertNftTable = "proxy_suite_mitm";
    # Its rule, ahead of the global TUN's (tunAutoRouteRulePriority): mitmproxy's own UDP
    # (mitm.udp) is marked as it leaves, and a TUN that came up later would take it first.
    mitmDivertRulePriority = 8987;
    # The backend's end of it. Loopback carries far more than a guest's MTU: a whole
    # 1500-byte datagram goes in one packet.
    mitmUdpAddresses = [
      "10.0.0.1/32"
      "fd6d:6974:6d00::1/128"
    ];
    mitmUdpMtu = 1500;
    # The backend's listener for what mitmproxy sends on over UDP.
    mitmUdpReturnInbound = "mitm-udp-return";
    # Its SOCKS5 listener for the TUN backends' UDP to mitmproxy, which go there by an outbound
    # of the same tag as the tunnel (mitmUdpTag): "mitm-udp" is in every config.
    mitmUdpRelayInbound = "mitm-udp-in";

    # sing-box DNS server resolving through an "interface" AmneziaWG outbound.
    awgDnsServerTag = tag: "awg-dns-${tag}";

    tunAutoRouteTableIndex = 2022;
    tunAutoRouteRulePriority = 9000;
    # Pure-XRay global TUN, below 8998/8999 (AmneziaWG and tg-ws-proxy bypasses).
    # proxyMark sockets and proxy-suite's own daemons (the inbound XRay, replies to its
    # clients included) stay out of the TUN.
    xrayTunMarkBypassRulePriority = 8992;
    xrayTunServiceUserRulePriority = 8993;
    xrayTunPerAppTunRulePriority = 8995;
    # DNS stays in the TUN for fakedns, even to a LAN resolver.
    xrayTunDnsRulePriority = 8996;
    # Routes more specific than default (LAN, container bridges) skip the TUN, so
    # replies to connections from there leave the way they came.
    xrayTunMainRulePriority = 8997;

    globalTunIPv6Address = "fd66:19::1/64";
    globalTunIPv6RoutePrefix = "fd66:19::/64";
    perAppTunIPv6Address = "fd66:20::1/64";
    perAppTunIPv6RoutePrefix = "fd66:20::/64";

    xrayDnsBridgePorts = {
      socks = 18533;
      tun = 18534;
      perAppTun = 18535;
    };

    # One loopback VLESS inbound per stack's XRay sidecar, however many outbounds it carries.
    xraySidecarPorts = {
      socks = 33080;
      tun = 33180;
      perAppTun = 33280;
    };
  };

  # Subscription tags are deliberately not accepted: they only exist at runtime.
  invalidInboundViaTargets = builtins.filter (
    tag: !builtins.elem tag outboundTags
  ) proxyInboundViaChain;

  invalidRoutingTargets = lib.unique (
    map (rule: rule.outbound) (
      builtins.filter (
        rule: !builtins.elem rule.outbound (builtinTags ++ effectiveOutboundTags ++ groupTags)
      ) proxyCfg.routing.rules
    )
  );
in
{
  inherit
    proxyCfg
    localProxy
    singBoxLogLevel
    xrayLogLevel
    connectionLogEnabled
    xhttpXmuxJq
    singBoxCfg
    xrayCfg
    proxyEnabled
    socksEnabled
    singBoxEnabled
    xrayEnabled
    hybridEnabled
    pureXrayEnabled
    activeBackend
    perAppRoutingCfg
    globalTun
    globalTproxy
    tproxyLanSysctl
    killSwitchEnabled
    killSwitchDirectFallbacks
    ruleSets
    ruleSetsEnabled
    declaredAsns
    asnTag
    asnPath
    perAppRoutingTun
    perAppRoutingTproxy
    zapretCfg
    zapretEngine
    perAppZapretCfg
    perAppZapretEnabled
    perAppProfileUnits
    perAppKeepRunning
    perAppKeptViaKeys
    perAppGlobalModes
    perAppStandbyGlobalModes
    zapretGlobalEnabled
    zapretCutoffEnabled
    zapretCutoffProxyFallback
    zapret2DirectSync
    zapret2DirectIpv4Only
    zapret2ProxyFallback
    userControlCfg
    userControlEnabled
    userControlAllows
    userControlGroupScopes
    userControlExtraGroupsFor
    userControlAnyAllows
    userControlExtraGroups
    sshProxyCfg
    sshProxyOutboundEnabled
    sshProxyNativeOutbound
    sshProxyUnitEnabled
    warpCfg
    warpOutboundEnabled
    warpDeviceNames
    torCfg
    torOutboundTag
    torOutboundEnabled
    torRouteOnion
    mitmCfg
    mitmOutboundTag
    mitmOutboundEnabled
    mitmUpstreamSelector
    mitmListenerEnabled
    mitmListenerAuth
    mitmListenerHost
    mitmInterfacesEnabled
    mitmInterfacesSysctl
    mitmUdpEnabled
    mitmUdpTag
    mitmRoutingEnabled
    divertedInterfaces
    bridgeNetfilterOff
    whitelistBypassCfg
    whitelistBypassJoiners
    torOnionEnabled
    torOnionInbounds
    proxyInboundOnionCapable
    awgGlobalProfiles
    awgGlobalAvailable
    awgRuntimeGlobal
    awgRuntimeOutbounds
    awgRuntimeIfaceOutbounds
    awgOutbounds
    awgInterfaceOutbounds
    awgTunnelOutbounds
    perAppViaInterfaceOutbounds
    perAppViaRuntime
    perAppViaProfiles
    perAppViaTarget
    perAppViaDirect
    perAppViaAmbiguous
    perAppViaMarks
    perAppPinSlots
    perAppPinEnabled
    perAppPinTproxy
    perAppPinTun
    proxyInboundsCfg
    proxyInboundsEnabled
    proxyInbounds
    proxyInboundsRuntimeEnabled
    proxyInboundsManagerCfg
    proxyInboundsManagerEnabled
    proxyInboundsSpeedLimits
    proxyInboundsRuntimeVias
    proxyInboundRuntimePorts
    proxyInboundRuntimeSinglePorts
    proxyInboundRuntimePortRanges
    proxyInboundsAwg
    proxyInboundsSingBox
    singBoxInboundTypes
    singBoxInboundSlots
    proxyInboundIsUdpOnly
    proxyInboundsRouteOnion
    proxyInboundsNeedLocalProxy
    proxyInboundsResolveInSingBox
    proxyInboundsServerSource
    proxyInboundsSelfSources
    proxyInboundsGuardPrivate
    proxyInboundsLoopback
    proxyInboundsLoopbackSingBox
    hopPorts
    proxyInboundsHostPorts
    proxyInboundsHostClosedPorts
    proxyInboundsGuardStrategy
    proxyInboundViaTags
    proxyInboundViaOutbounds
    invalidInboundViaTargets
    proxyInboundPorts
    proxyInboundFirewallPorts
    proxyInboundFirewallUdpPorts
    constants
    selectionMode
    builtinTags
    outboundTags
    effectiveOutboundTags
    subscriptionTags
    groupTags
    outboundGroupsWatch
    clashBrokerEnabled
    clashBrokerGroups
    hasSubscriptions
    hasAvailableOutbounds
    collapseNamedOutbounds
    clashApiEnabled
    invalidRoutingTargets
    ;
}
