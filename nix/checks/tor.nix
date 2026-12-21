{
  checkLib,
  pkgs,
  evalProxySuite,
  mkBadProxySuiteFixture,
  mkFailingAssertions,
  mkRouting,
  mkTunConfig,
  mkTProxyConfig,
  mkInboundsSpec,
  mkInboundsConfig,
  mkProxyCtlDerived,
}:

let
  inherit (checkLib) ok mkProxySuite;
  generated = import ./read-generated.nix;
  inherit (pkgs) lib;
  inherit (lib) hasInfix;

  listener = {
    type = "vless";
    port = 10443;
    users = [ "user" ];
  };

  mkFixture =
    backend: settings:
    evalProxySuite [
      {
        system.stateVersion = "26.05";
        services.proxy-suite = lib.recursiveUpdate {
          enable = true;
          inbounds.users.user.uuidFile = "/run/secrets/uuid";
          tor = {
            enable = true;
            asOutbound = true;
          };
          proxy = {
            enable = true;
            inherit backend;
            tun.enable = true;
            outbounds = [
              {
                tag = "vps";
                url = "http://vps.example.com:8080";
              }
            ];
          };
        } settings;
      }
    ];
  # Only proxy-suite's: these fixtures are not bootable systems.
  failedAssertions =
    fixture:
    map (a: a.message) (
      builtins.filter (a: !a.assertion && lib.hasPrefix "proxy-suite" a.message) fixture.config.assertions
    );
  services = fixture: fixture.config.systemd.services;
  socksStartOf =
    fixture: generated.readDerivation (services fixture).proxy-suite-socks.serviceConfig.ExecStart;
  torStartOf =
    fixture: generated.readDerivation (services fixture).proxy-suite-tor.serviceConfig.ExecStart;
  dnsOut =
    config: (lib.head (builtins.filter (o: o.tag == "dns-out") config.outbounds)).settings.rules;

  singBox = mkFixture "sing-box" { };
  singBoxStart = socksStartOf singBox;
  singBoxTorStart = torStartOf singBox;
  singBoxTun = mkTunConfig singBox;
  singBoxModes = (mkRouting singBox).singBoxRouteModeRules;
  singBoxTorUnit = (services singBox).proxy-suite-tor;
  singBoxTProxy = mkTProxyConfig (
    mkFixture "sing-box" {
      proxy.tun.enable = false;
      proxy.tproxy.enable = true;
    }
  );

  xray = mkFixture "xray" { proxy.tproxy.enable = true; };
  xrayStart = socksStartOf xray;
  xrayRouting = mkRouting xray;

  hybrid = mkFixture "hybrid" { };
  hybridStart = socksStartOf hybrid;

  controlled = mkFixture "sing-box" { userControl.enable = true; };

  relayTorStart = torStartOf (mkFixture "sing-box" { tor.clientOnly = false; });

  awakeTorStart = torStartOf (mkFixture "sing-box" { tor.keepAwake = true; });

  noOnion = mkFixture "sing-box" { tor.routeOnion = false; };
  noOnionTun = mkTunConfig noOnion;

  bridges = mkFixture "sing-box" {
    tor = {
      bridges.lines = [
        "obfs4 192.0.2.1:443 0123456789ABCDEF0123456789ABCDEF01234567 cert=x iat-mode=0"
      ];
      bridges.file = "/run/secrets/tor-bridges";
    };
  };
  bridgesStart = torStartOf bridges;

  viaProxy = mkFixture "sing-box" {
    tor.upstream = "proxy";
    proxy.listener.auth = {
      username = "local-user";
      passwordFile = "/run/secrets/local-proxy-password";
    };
  };
  viaProxyStart = torStartOf viaProxy;
  viaProxyTor = (services viaProxy).proxy-suite-tor;

  onion = mkProxySuite {
    enable = true;
    tor = {
      enable = true;
      onionService = {
        enable = true;
        secretKeyFile = "/run/secrets/hs_ed25519_secret_key";
      };
    };
    inbounds = {
      enable = true;
      users.user.uuidFile = "/run/secrets/uuid";
      serverAddress = "vpn.example.com";
      routing.via = "direct";
      listeners.plain = listener;
      listeners.shared = listener // {
        port = 10444;
        address = "127.0.0.1";
        sharePort = 443;
      };
    };
  };
  # An exit node: its clients' .onion names still reach Tor, through the local proxy.
  exitInbounds = {
    inbounds = {
      enable = true;
      users.user.uuidFile = "/run/secrets/uuid";
      serverAddress = "vpn.example.com";
      routing.via = "direct";
      listeners.plain = listener;
      listeners.closed = listener // {
        port = 10445;
        via = "block";
      };
    };
  };
  exitNode = mkFixture "sing-box" exitInbounds;
  exitNodeConfig = mkInboundsConfig exitNode;
  # Past the stats API's own rule, which matches only its inbound.
  exitNodeRules = builtins.tail exitNodeConfig.routing.rules;
  exitNodeNoOnion = mkInboundsConfig (
    mkFixture "sing-box" (exitInbounds // { tor.routeOnion = false; })
  );
  # Pure XRay, whose mixed-in takes those names behind the inbounds' guard.
  xrayExitRules = (mkTProxyConfig (mkFixture "xray" exitInbounds)).routing.rules;

  # inbounds.routing.blockPrivate's resolve guard must come after the .onion rule: resolving
  # a .onion name fails, and the connection with it. autoProxy's probe pins sit first.
  guardFilter = pkgs.writeText "proxy-suite-tor-guard-check.jq" (
    import ../../modules/proxy-suite/service/script-blocks/backend-jq-filter.nix {
      inherit lib;
      pureXrayEnabled = false;
      proxyInboundsGuardPrivate = true;
      selectionMode = "selector";
    }
  );
  guardRouteRules = pkgs.writeText "proxy-suite-tor-guard-rules.json" (
    builtins.toJSON (
      (mkRouting exitNode).singBoxRouteModeRules.common
      ++ [
        {
          domain_suffix = [ "ru" ];
          outbound = "direct";
        }
      ]
    )
  );
  guardRuntime = pkgs.runCommand "proxy-suite-tor-guard-check" { nativeBuildInputs = [ pkgs.jq ]; } ''
    echo '{"inbounds":[],"outbounds":[],"dns":{"rules":[]},"route":{"rules":[]}}' |
      jq --slurpfile obs <(echo '[]') --argjson auth_enabled false --arg user "" --arg password "" \
        --argjson route_enabled true --slurpfile route_rules ${guardRouteRules} \
        --arg route_final proxy --arg dns_final remote --argjson clear_dns_rules false \
        --slurpfile probe_inbounds <(echo '[]') --slurpfile autoproxy_rule_sets <(echo '[]') \
        --slurpfile autoproxy_rules <(echo '[]') \
        --slurpfile probe_pin_rules <(echo '[{"inbound":["probe-in-0"],"outbound":"direct"}]') \
        -f ${guardFilter} > rules.json
    jq -e '
      .route.rules as $r
      | ($r | map(.domain_suffix? == ["onion"]) | index(true)) as $onion
      | ($r | map(.inbound? == ["mixed-in"] and .action? == "resolve") | index(true)) as $guard
      | ($r | map(.domain_suffix? == ["ru"]) | index(true)) as $ru
      | $onion != null and $guard > $onion and $guard < $ru
    ' rules.json
    touch $out
  '';

  onionStart = torStartOf onion;
  onionSpec = mkInboundsSpec onion;
  onionInbounds = (services onion).proxy-suite-inbounds;

  invalidAssertions = mkFailingAssertions mkBadProxySuiteFixture (
    map
      (
        case:
        lib.recursiveUpdate {
          enable = true;
          inbounds.users.user.uuidFile = "/run/secrets/uuid";
        } case
      )
      [
        # Enabled but used for nothing.
        { tor.enable = true; }
        # An outbound without a backend.
        {
          tor = {
            enable = true;
            asOutbound = true;
          };
        }
        # "tor" is taken.
        {
          tor = {
            enable = true;
            asOutbound = true;
          };
          proxy = {
            enable = true;
            outbounds = [
              {
                tag = "tor";
                url = "http://proxy.example.com:8080";
              }
            ];
          };
        }
        # Snowflake ignores Socks5Proxy.
        {
          tor = {
            enable = true;
            asOutbound = true;
            upstream = "proxy";
            bridges.lines = [ "snowflake 192.0.2.3:80 2B280B23E1107BB62ABFC40DDCC8824814F80A72" ];
          };
          proxy = {
            enable = true;
            outbounds = [
              {
                tag = "vps";
                url = "http://vps.example.com:8080";
              }
            ];
          };
        }
        # Upstream through the proxy with Tor its only outbound: Tor through itself.
        {
          tor = {
            enable = true;
            asOutbound = true;
            upstream = "proxy";
          };
          proxy.enable = true;
        }
        # The SOCKS port on the proxy's own.
        {
          tor = {
            enable = true;
            asOutbound = true;
            socksPort = 1080;
          };
          proxy = {
            enable = true;
            listener.port = 1080;
          };
        }
        # An onion service without inbounds, and one naming a listener that is not there.
        {
          tor = {
            enable = true;
            onionService.enable = true;
          };
        }
        {
          tor = {
            enable = true;
            onionService = {
              enable = true;
              listeners = [ "missing" ];
            };
          };
          inbounds = {
            enable = true;
            routing.via = "direct";
            listeners.plain = listener;
          };
        }
        # Two listeners on one onion port.
        {
          tor = {
            enable = true;
            onionService.enable = true;
          };
          inbounds = {
            enable = true;
            routing.via = "direct";
            listeners.a = listener // {
              sharePort = 443;
            };
            listeners.b = listener // {
              port = 10444;
              sharePort = 443;
            };
          };
        }
      ]
  );
in
{
  runtime = guardRuntime;

  assertions = [
    (
      assert failedAssertions exitNode == [ ];
      assert
        lib.head exitNodeRules == {
          type = "field";
          ruleTag = "inbound-tor-onion";
          domain = [ "domain:onion" ];
          inboundTag = [ "plain" ];
          outboundTag = "proxy";
        };
      assert lib.any (o: o.tag == "proxy") exitNodeConfig.outbounds;
      assert builtins.elem "proxy-suite-socks.service" (services exitNode).proxy-suite-inbounds.wants;
      assert !(lib.any (r: r.ruleTag or "" == "inbound-tor-onion") exitNodeNoOnion.routing.rules);
      assert
        !(lib.any (r: r.ruleTag or "" == "inbound-tor-onion") (mkInboundsConfig onion).routing.rules);
      true
    )
    (ok (
      lib.all (f: failedAssertions f == [ ]) [
        singBox
        xray
        hybrid
        noOnion
        bridges
        viaProxy
        onion
      ]
    ))

    # Every backend dials Tor's SOCKS listener as the "tor" outbound.
    (ok (
      hasInfix ''{"server":"127.0.0.1","server_port":18530,"tag":"tor","type":"socks"}'' singBoxStart
    ))
    (ok (
      hasInfix ''{"protocol":"socks","settings":{"address":"127.0.0.1","port":18530},"tag":"tor"}'' xrayStart
    ))
    (ok (hasInfix ''"tag":"tor","type":"socks"'' hybridStart))
    # Only rules and detours reach it: never selected, tested, or used as an autoProxy exit.
    (
      assert
        hasInfix ''(if length > 1 then ["tor"] else [] end) as $tor'' singBoxStart
        && hasInfix ''(.tag | ltrimstr("proxy-suite-ob-")) != "tor"'' singBoxStart;
      true
    )
    # Not after Tor: with upstream = "proxy" that would be a cycle.
    (
      assert
        builtins.elem "proxy-suite-tor.service" (services singBox).proxy-suite-socks.wants
        && !(builtins.elem "proxy-suite-tor.service" (services singBox).proxy-suite-socks.after)
        && builtins.elem "proxy-suite-socks.service" viaProxyTor.after;
      true
    )

    # .onion goes to Tor in every route mode, after DNS hijack and sniffing.
    (
      assert
        builtins.elemAt singBoxModes.common 2 == {
          domain_suffix = [ "onion" ];
          outbound = "tor";
        };
      true
    )
    # Then the loopback hops, Tor's SOCKS port among them: a name on one is looked up first,
    # so one resolving to loopback is refused as the address is.
    (
      assert
        lib.sublist 3 2 singBoxModes.common == [
          {
            port = [ 18530 ];
            action = "resolve";
          }
          {
            ip_cidr = [
              "127.0.0.0/8"
              "::1/128"
              "0.0.0.0/32"
              "::/128"
              "::ffff:127.0.0.0/104"
              "::ffff:0.0.0.0/128"
            ];
            port = [ 18530 ];
            action = "reject";
          }
        ];
      true
    )
    (
      # Ahead of the loopback guard, which every route mode keeps right after it: the guard's
      # ip match would look the onion name up (IPOnDemand).
      assert
        lib.head xrayRouting.xrayRouteModeRules.common == {
          type = "field";
          ruleTag = "tor-onion";
          domain = [ "domain:onion" ];
          outboundTag = "tor";
        }
        &&
          lib.take (builtins.length xrayRouting.xrayRouteModeRules.common) xrayRouting.xrayRoutingRules
          == xrayRouting.xrayRouteModeRules.common
        # Sniffing must not turn a transparent client's connection into one to this host.
        && (builtins.elemAt xrayRouting.xrayRoutingRules 1).ruleTag == "guard-loopback-ip"
        && (builtins.elemAt xrayRouting.xrayRoutingRules 1).outboundTag == "block";
      true
    )
    # Likewise ahead of the inbounds' guard on mixed-in, which sits before the common rules.
    (
      let
        at = tag: lib.lists.findFirstIndex (rule: rule.ruleTag or "" == tag) null xrayExitRules;
      in
      assert at "inbounds-tor-onion" != null && at "inbounds-private-guard" != null;
      assert
        builtins.elemAt xrayExitRules (at "inbounds-tor-onion") == {
          type = "field";
          ruleTag = "inbounds-tor-onion";
          inboundTag = [ "mixed-in" ];
          domain = [ "domain:onion" ];
          outboundTag = "tor";
        };
      assert at "inbounds-tor-onion" < at "inbounds-private-guard";
      true
    )
    (
      assert
        !(lib.any (r: r ? domain_suffix) (mkRouting noOnion).singBoxRouteModeRules.common)
        && !(lib.any (r: r ? domain_suffix) noOnionTun.dns.rules);
      true
    )
    # Onion names never reach a resolver: a fake address where traffic is captured, NXDOMAIN elsewhere.
    (
      assert
        lib.take 2 singBoxTun.dns.rules == [
          {
            inbound = [ "tun-in" ];
            domain_suffix = [ "onion" ];
            query_type = [
              "A"
              "AAAA"
            ];
            server = "fakeip";
          }
          {
            domain_suffix = [ "onion" ];
            action = "predefined";
            rcode = "NXDOMAIN";
          }
        ]
        && lib.any (s: s.tag == "fakeip") singBoxTun.dns.servers;
      true
    )
    (
      assert
        (lib.head singBoxTProxy.dns.rules).inbound == [
          "tproxy-in"
          "tproxy-in6"
        ]
        && lib.any (s: s.tag == "fakeip") singBoxTProxy.dns.servers;
      true
    )
    (
      assert
        lib.take 2 (dnsOut (mkTunConfig xray)) == [
          {
            action = "hijack";
            qType = "1,28";
            domain = [ "domain:onion" ];
          }
          {
            action = "return";
            rCode = 3;
            domain = [ "domain:onion" ];
          }
        ]
        && (lib.head (dnsOut (mkTProxyConfig xray))).action == "return";
      true
    )

    # Tor runs as a user of its own, which TUN and TProxy let through as they do the service
    # user, and keeps its keys private: no other daemon's compromise reaches its control
    # socket or onion key.
    (
      assert
        singBoxTorUnit.serviceConfig.User == "proxy-suite-tor"
        && singBoxTorUnit.serviceConfig.StateDirectory == "proxy-suite/tor"
        && singBoxTorUnit.serviceConfig.StateDirectoryMode == "0700";
      true
    )
    (
      assert
        hasInfix "SocksPort 127.0.0.1:18530" singBoxTorStart
        && hasInfix "DNSPort 0" singBoxTorStart
        && hasInfix "ClientOnly 1" singBoxTorStart
        && !(hasInfix "ClientOnly" relayTorStart)
        && !(hasInfix "Dormant" singBoxTorStart)
        && hasInfix "DormantTimeoutEnabled 0" awakeTorStart
        && hasInfix "DormantCanceledByStartup 1" awakeTorStart
        && hasInfix "ControlSocket unix:$RUNTIME_DIRECTORY/control/socket" singBoxTorStart
        && !(hasInfix "UseBridges" singBoxTorStart)
        && !(hasInfix "Socks5Proxy" singBoxTorStart)
        && !(hasInfix "HiddenService" singBoxTorStart);
      true
    )
    # The control socket is Tor's alone, with userControl or without: with it the group could
    # publish any loopback port as an onion service. `proxy-ctl tor newnym` goes through a
    # unit running as Tor's own user, which polkit's "services" scope may start.
    (
      assert
        (services controlled).proxy-suite-tor.serviceConfig.Group == "proxy-suite-tor"
        && hasInfix "mkdir -p -m 0700" (torStartOf controlled)
        && !(hasInfix "ControlSocketsGroupWritable" (torStartOf controlled))
        && (services controlled) ? proxy-suite-tor-newnym
        && (services controlled).proxy-suite-tor-newnym.serviceConfig.User == "proxy-suite-tor"
        && (services controlled).proxy-suite-tor-newnym.serviceConfig.NoNewPrivileges
        &&
          (services controlled).proxy-suite-tor-newnym.serviceConfig.RestrictAddressFamilies == [
            "AF_UNIX"
          ]
        && hasInfix "\"proxy-suite-tor-newnym.service\"" (controlled.config.security.polkit.extraConfig)
        && singBoxTorUnit.serviceConfig.Group == "proxy-suite-tor"
        && builtins.elem "proxy-suite-tor" singBox.config.services.proxy-suite.internal.systemUsers
        && !(singBoxTorUnit.serviceConfig ? ExecStartPre)
        &&
          (mkProxyCtlDerived singBox).wrapperEnv.TOR_CONTROL_SOCKET == "/run/proxy-suite-tor/control/socket";
      true
    )
    (
      assert
        hasInfix "UseBridges 1" bridgesStart
        && hasInfix "/bin/lyrebird" bridgesStart
        && hasInfix "ClientTransportPlugin snowflake exec" bridgesStart
        && hasInfix "Bridge obfs4 192.0.2.1:443 " bridgesStart
        && hasInfix ''"$CREDENTIALS_DIRECTORY/bridges"'' bridgesStart
        && builtins.elem "bridges:/run/secrets/tor-bridges" (services bridges)
        .proxy-suite-tor.serviceConfig.LoadCredential;
      true
    )
    # Through the local proxy, with its password read at start, never written to the store.
    (
      assert
        hasInfix "Socks5Proxy 127.0.0.1:1080" viaProxyStart
        && hasInfix "echo 'Socks5ProxyUsername \"local-user\"'" viaProxyStart
        && hasInfix ''"$CREDENTIALS_DIRECTORY/proxy-password"'' viaProxyStart
        && builtins.elem "proxy-password:/run/secrets/local-proxy-password" viaProxyTor.serviceConfig.LoadCredential;
      true
    )
    # Through the local proxy Tor still runs as its own user, which must exist.
    (
      assert
        viaProxyTor.serviceConfig.User == "proxy-suite-tor"
        && viaProxy.config.users.users.proxy-suite-tor.isSystemUser
        && viaProxy.config.users.groups ? proxy-suite-tor;
      true
    )

    # The onion service forwards each listener's share port to where it listens.
    (
      assert
        hasInfix "HiddenServiceDir $STATE_DIRECTORY/onion" onionStart
        && hasInfix "HiddenServicePort 10443 127.0.0.1:10443" onionStart
        && hasInfix "HiddenServicePort 443 127.0.0.1:10444" onionStart
        && hasInfix "SocksPort 0" onionStart
        && !(hasInfix "hs_ed25519_secret_key" onionStart)
        && hasInfix "proxy-suite-tor-onion-key" (
          toString (services onion).proxy-suite-tor.serviceConfig.ExecStartPre
        );
      true
    )
    (
      assert
        lib.sort (a: b: a < b) onionSpec.onionListeners == [
          "plain"
          "shared"
        ]
        && builtins.elem "proxy-suite-tor.service" onionInbounds.after
        && builtins.elem "proxy-suite-tor.service" onionInbounds.wants;
      true
    )
    (ok (!(onion.config.systemd.services ? proxy-suite-socks)))
  ]
  ++ invalidAssertions;
}
