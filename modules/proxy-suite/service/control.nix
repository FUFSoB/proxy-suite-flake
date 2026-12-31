# Builds proxy-ctl from global proxy-suite state and per-app routing metadata.
{ ctx }:

let
  inherit (ctx)
    lib
    localProxy
    packages
    cfg
    singBoxCfg
    proxyCfg
    perAppRoutingCfg
    perAppRoutingTun
    perAppRoutingTproxy
    perAppZapretCfg
    zapretEngine
    zapretGlobalEnabled
    zapretCutoffEnabled
    constants
    selectionMode
    userControlCfg
    proxyInboundsCfg
    proxyInboundsEnabled
    proxyInboundsRuntimeEnabled
    proxyInboundsSpecFile
    amneziaWgProfileNamesFile
    awgRuntimeGlobal
    awgRuntimeOutbounds
    awgRuntimeIfaceOutbounds
    perAppViaRuntime
    proxySuiteScriptsDir
    ruleSets
    routeModeRulesFile
    pkgs
    ;
  inherit (ctx.scripts)
    subscriptionTagsFile
    subscriptionCacheDir
    subscriptionMetaDir
    subscriptionSettingsFile
    routeModeStateFile
    proxyInboundsLinksFile
    proxyInboundsSubscriptionsFile
    ;
  inherit (ctx.perAppRouting)
    perAppViaFile
    perAppRoutingProfilesFile
    proxychainsConfigFile
    proxychainsQuietArg
    ;
  proxyInboundsSubscriptionsBaseUrl = proxyInboundsCfg.subscriptions.baseUrl;
  proxyInboundsXray = "${proxyInboundsCfg.package}/bin/xray";
  guiRefreshInterval = cfg.gui.refreshInterval;
  guiFloating = cfg.gui.floating;
  # proxy_ctl.py reads these as "1"/"0" strings.
  flag = enabled: if enabled then "1" else "0";
  # services.proxy-suite.tui.tabs and hideTabs, as the front ends read a tab directory
  # (proxy_model.read_declared): tabs/<id>.json and settings.json.
  tuiDir = pkgs.linkFarm "proxy-suite-tui" (
    lib.mapAttrsToList (_: tab: {
      name = "tabs/${tab.id}.json";
      path = pkgs.writeText "proxy-suite-tab-${tab.id}.json" (builtins.toJSON tab);
    }) cfg.tui.tabs
    ++ [
      {
        name = "settings.json";
        path = pkgs.writeText "proxy-suite-tui-settings.json" (
          builtins.toJSON { hide = cfg.tui.hideTabs; }
        );
      }
    ]
  );
in
{
  proxyCtl = packages.mkProxyCtl {
    inherit
      guiRefreshInterval
      guiFloating
      subscriptionTagsFile
      perAppRoutingProfilesFile
      proxychainsConfigFile
      amneziaWgProfileNamesFile
      ;
    withSystemd = constants.serviceManager != "supervisor";
    withLnav = cfg.tools.lnav.enable;
    withCurlImpersonate = cfg.tools.curlImpersonate.enable;
    env = {
      CLASH_API = "http://127.0.0.1:${toString singBoxCfg.clashApiPort}";
      # What `proxy groups watch` runs against: the Clash loop on sing-box, the
      # probe-and-repin variant on pure Xray.
      PROXY_BACKEND = proxyCfg.backend;
      # The declared tabs' directory; a user's ~/.config/proxy-suite/tui comes after it.
      TUI_DIR = toString tuiDir;
      # The TUN backends' own, root's alone (`debug conns --backend`).
      CLASH_API_TUN = "http://127.0.0.1:${toString constants.globalTunClashApiPort}";
      CLASH_API_PER_APP_TUN = "http://127.0.0.1:${toString constants.perAppTunClashApiPort}";
      SELECTION = selectionMode;
      SUB_TAGS_FILE = toString subscriptionTagsFile;
      SUB_CACHE_DIR = subscriptionCacheDir;
      SUB_META_DIR = subscriptionMetaDir;
      SUB_SETTINGS_FILE = toString subscriptionSettingsFile;
      RULE_SETS_FILE = toString (
        pkgs.writeText "proxy-suite-control" (
          builtins.toJSON (map (rs: { inherit (rs) name path; }) ruleSets)
        )
      );
      PER_APP_ROUTING_ENABLED = flag perAppRoutingCfg.enable;
      PER_APP_ROUTING_PROXYCHAINS_ENABLED = flag perAppRoutingCfg.proxychains.enable;
      PER_APP_ROUTING_TUN_ENABLED = flag perAppRoutingTun.enable;
      PER_APP_ROUTING_TPROXY_ENABLED = flag perAppRoutingTproxy.enable;
      PER_APP_ROUTING_ZAPRET_ENABLED = flag perAppZapretCfg.enable;
      PER_APP_ROUTING_PROFILES_FILE = toString perAppRoutingProfilesFile;
      # And the ones `apps add` adds.
      RUNTIME_APPS_DIR = constants.runtimeAppsDir;
      # The outbounds `apps run --via` takes, tag -> its interface and mark.
      PER_APP_VIA_FILE = toString perAppViaFile;
      # And the runtime ones, on their own interfaces (<tag>.iface in the outbound spool).
      PER_APP_VIA_RUNTIME = flag perAppViaRuntime;
      # And global AmneziaWG profiles, each brought up apart for the apps.
      PER_APP_VIA_PROFILES = flag ctx.perAppViaProfiles;
      # Any other outbound, through a pin slot of these routes.
      PER_APP_PIN_TPROXY = flag ctx.perAppPinTproxy;
      PER_APP_PIN_TUN = flag ctx.perAppPinTun;
      PROXYCHAINS_CONFIG = toString proxychainsConfigFile;
      PROXYCHAINS_QUIET_ARG = lib.removeSuffix " " proxychainsQuietArg;
      ROUTE_MODE_STATE_FILE = routeModeStateFile;
      # The configuration's routing in sections, each at its priority ("sections"), and the
      # rules `proxy rules` adds: its spool, and what root rendered of it.
      ROUTING_RULES_FILE = toString routeModeRulesFile;
      RUNTIME_ROUTING_DIR = constants.runtimeRoutingDir;
      ROUTING_RULES_DIR = constants.routingRulesDir;
      GEODATA_GEOSITE_DIR = "${cfg.geodata.singBox.geosite}/share/sing-box/rule-set";
      GEODATA_GEOIP_DIR = "${cfg.geodata.singBox.geoip}/share/sing-box/rule-set";
      DEFAULT_ROUTE_MODE = if proxyCfg.routing.default == "proxy" then "blacklist" else "whitelist";
      AWG_PROFILES_FILE = toString amneziaWgProfileNamesFile;
      # The WARP devices behind outbounds, each with the unit that carries it.
      WARP_DEVICES = builtins.toJSON (
        lib.optionals (ctx.warpCfg.enable && ctx.warpCfg.asOutbound != null) (
          map (d: {
            inherit (d) tag;
            unit = if ctx.warpCfg.asOutbound == "singBox" then d.tunnelUnit else "proxy-suite-awg-${d.tag}";
          }) ctx.warpCfg.devices
        )
      );
      # Profiles and outbounds added with `awg add` and `proxy outbounds add`.
      AWG_RUNTIME_GLOBAL = flag awgRuntimeGlobal;
      AWG_RUNTIME_OUTBOUNDS = flag awgRuntimeOutbounds;
      AWG_RUNTIME_DIR = constants.runtimeAwgDir;
      AWG_CONFIG_TOOL = "${proxySuiteScriptsDir}/amneziawg_config.py";
      AWG_TUNNEL_BASE_PORT = toString constants.awgRuntimeTunnelBasePort;
      AWG_TUNNEL_SLOTS = toString constants.awgRuntimeTunnelSlots;
      AWG_RUNTIME_IFACE_OUTBOUNDS = flag awgRuntimeIfaceOutbounds;
      AWG_RUNTIME_OUTBOUND_KIND = cfg.amneziaWg.runtime.outboundKind;
      AWG_IFACE_SLOTS = toString constants.awgRuntimeIfaceSlots;
      WL_FILE = toString (
        pkgs.writeText "proxy-suite-control" (
          builtins.toJSON (
            lib.optionals cfg.whitelistBypass.enable (
              lib.mapAttrsToList (name: c: {
                inherit name;
                inherit (c) platform;
                role = "creator";
                # Set in the configuration: `wl new` cannot drop it.
                fixedLink = c.linkFile != null;
              }) cfg.whitelistBypass.creators
              ++ lib.mapAttrsToList (name: j: {
                inherit name;
                inherit (j) platform;
                role = "joiner";
              }) cfg.whitelistBypass.joiners
            )
          )
        )
      );
      INBOUNDS_ENABLED = flag proxyInboundsEnabled;
      INBOUNDS_LINKS_FILE = proxyInboundsLinksFile;
      INBOUNDS_STATS_FILE = constants.inboundStatsFile;
      INBOUNDS_API = "unix://${constants.inboundStatsApiSocket}";
      INBOUNDS_SUBS_FILE = proxyInboundsSubscriptionsFile;
      INBOUNDS_SUB_BASE_URL =
        if proxyInboundsSubscriptionsBaseUrl == null then "" else proxyInboundsSubscriptionsBaseUrl;
      # inbounds.runtime: the users and listeners proxy-ctl adds go through this tool, which
      # reads what it may use from the spec.
      INBOUNDS_RUNTIME_ENABLED = flag proxyInboundsRuntimeEnabled;
      INBOUNDS_RUNTIME_TOOL = "${proxySuiteScriptsDir}/inbound_runtime.py";
      INBOUNDS_SPEC_FILE = "${proxyInboundsSpecFile}";
      # inbounds.manager: `inbounds users show|set|...`, bans, export and import go to its API.
      INBOUNDS_MANAGER_SOCKET =
        if ctx.proxyInboundsManagerEnabled then constants.inboundsManagerApiSocket else "";
      # Only the system-wide instance reads the site lists; per-app zapret handles all traffic.
      ZAPRET_AUTO_ENABLED = flag (zapretEngine == "zapret2" && zapretGlobalEnabled);
      ZAPRET_STATE_DIR = constants.zapret2StateDir;
      ZAPRET_STRATEGIES_FILE = constants.zapret2StrategiesFile;
      ZAPRET_CUTOFF_ENABLED = flag zapretCutoffEnabled;
      ZAPRET_CUTOFF_DIR = constants.zapret2CutoffDir;
      ZAPRET_DIRECT_DIR = constants.zapret2DirectDir;
      OUTBOUND_INVENTORY_FILE = constants.outboundInventoryFile;
      RUNTIME_OUTBOUNDS_DIR = constants.runtimeOutboundsDir;
      RUNTIME_SUBS_DIR = constants.runtimeSubscriptionsDir;
      # The autonomous systems' address lists (asn.nix), for `proxy rulesets list`.
      ASN_DIR = constants.asnDir;
      RUNTIME_SUBS_ALLOW_HTTP = flag proxyCfg.runtimeSubscriptions.allowHttp;
      USER_CONTROL_GROUP = userControlCfg.group;
      # {group: [scopes]}: what proxy-suite-clash-api lets each group's members ask.
      USER_CONTROL_GROUPS = builtins.toJSON ctx.clashBrokerGroups;
      LOCAL_PROXY_URL = "http://${localProxy.hostPart}:${toString proxyCfg.listener.port}";
      AUTOPROXY_ENABLED = flag proxyCfg.autoProxy.enable;
      AUTOPROXY_STATE_DIR = constants.autoProxyStateDir;
      AUTOPROXY_SPOOL_DIR = constants.autoProxySpoolDir;
      TOR_CONTROL_SOCKET = constants.torControlSocket;
      STATE_DIR = constants.stateDir;
      RUNTIME_DIR = constants.runtimeDir;
      SERVICE_MANAGER = constants.serviceManager;
      PRIVILEGED = flag constants.privileged;
    }
    # Only the engines this host runs, so the other stays out of the closure; unset,
    # proxy_ctl.py looks on PATH and skips what it cannot run.
    // lib.optionalAttrs ctx.singBoxEnabled {
      SING_BOX = "${singBoxCfg.package}/bin/sing-box";
    }
    // lib.optionalAttrs proxyInboundsEnabled {
      INBOUNDS_XRAY = proxyInboundsXray;
    }
    // lib.optionalAttrs ctx.clashBrokerEnabled {
      CLASH_BROKER = constants.clashBrokerSocket;
    }
    // lib.optionalAttrs cfg.mitm.enable (
      let
        m = ctx.mitmCfg;
      in
      {
        MITM_ENABLED = "1";
        MITM_OUTBOUND = flag ctx.mitmOutboundEnabled;
        MITM_SETTINGS_FILE = constants.mitmSettingsFile;
        # The options, which the settings there stand over.
        MITM_UPSTREAM = m.upstream;
        MITM_HOSTS = builtins.toJSON m.hosts;
        MITM_IGNORE_HOSTS = builtins.toJSON m.ignoreHosts;
        MITM_WEB = flag m.web.enable;
        MITM_SAVE_FLOWS = flag m.saveFlows;
        MITM_REQUEST_LOG = flag m.requestLog.enable;
        MITM_REQUEST_LOG_FILE = "${m.requestLogDir}/requests.jsonl";
        MITM_REQUEST_BODIES = flag m.requestLog.bodies;
        MITM_REQUEST_FLOWS_FILE = "${m.requestLogDir}/requests.mitm";
        # For `mitmdump -s` over flows kept before (`mitm requests --addon`).
        MITM_REQUEST_LOG_ADDON = "${ctx.proxySuiteScriptsDir}/mitm_request_log.py";
        MITM_WEB_PORT = toString m.web.port;
        MITM_WEB_PASSWORD_FILE = constants.mitmWebPasswordFile;
        MITM_FLOWS_FILE = "${m.dataDir}/flows.mitm";
        MITM_CA_FILE = constants.mitmCaFile;
        MITM_CA_BUNDLE = constants.mitmCaBundle;
        MITM_CA_SPKI_FILE = constants.mitmCaSpkiFile;
        MITM_CA_ANDROID_DIR = constants.mitmCaAndroidDir;
        # Firefox's profiles take the CA through it (`mitm run`).
        MITM_CERTUTIL = "${pkgs.nssTools}/bin/certutil";
        MITM_UDP = flag ctx.mitmUdpEnabled;
        # mitm.interfaces, which `mitm` checks bridge netfilter for (proxy.tproxy.bridgeNetfilter).
        MITM_INTERFACES = builtins.toJSON (lib.optionals ctx.mitmInterfacesEnabled m.interfaces);
        # `mitm addon load`: the spool root copies into mitmproxy as it starts, and where the
        # addons write.
        MITM_ADDONS_DIR = m.addonsDir;
        MITM_ADDONS_OUTPUT = "${m.requestLogDir}/addons";
      }
      # `mitm attach`: the socket, and the client addon the program runs with its own.
      // lib.optionalAttrs m.attach.enable {
        MITM_ATTACH_SOCKET = "${m.attachDir}/attach.sock";
        MITM_ATTACH_ADDON = "${ctx.proxySuiteScriptsDir}/mitm_attach_client.py";
      }
      // lib.optionalAttrs ctx.mitmListenerEnabled (
        {
          MITM_LISTENER_ADDRESS = m.listener.address;
          MITM_LISTENER_HOST = ctx.mitmListenerHost;
          MITM_LISTENER_PORT = toString m.listener.port;
        }
        // lib.optionalAttrs ctx.mitmListenerAuth {
          MITM_LISTENER_USER = m.listener.auth.username;
          MITM_LISTENER_PASSWORD_FILE = m.listener.auth.passwordFile;
        }
      )
    )
    // lib.optionalAttrs (constants.serviceManager == "supervisor") {
      SUPERVISOR_CTL = constants.systemctl;
    };
  };
}
