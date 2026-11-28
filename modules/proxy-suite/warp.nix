# Cloudflare WARP: the sing-box tunnel or AmneziaWG profile behind the "warp" outbound, the global
# AmneziaWG profile and, without a configFile, wgcf registration.
{
  lib,
  pkgs,
  cfg,
  derived,
}:

let
  w = derived.warpCfg;
  inherit (derived.constants) unprivilegedServiceConfig;
  inherit (derived.localProxy) auth host hostPart;
  listener = cfg.proxy.listener;
  passwordSource =
    if auth.passwordFile != null then
      auth.passwordFile
    else if auth.password != null then
      pkgs.writeText "proxy-suite-warp" auth.password
    else
      null;
  withProxyAuth = derived.localProxy.authEnabled;
  userinfo = lib.optionalString withProxyAuth ''
    userinfo=$(${pkgs.jq}/bin/jq -rn --arg u ${lib.escapeShellArg auth.username} \
      --rawfile p "$CREDENTIALS_DIRECTORY/proxy-password" '"\($u | @uri):\($p | rtrimstr("\n") | @uri)@"')
  '';

  registerScript = pkgs.writeShellScript "proxy-suite-warp" ''
    set -euo pipefail
    [ -s wgcf-profile.conf ] && exit 0

    register() {
      [ -s wgcf-account.toml ] || wgcf register --accept-tos
      wgcf generate
    }
    ${lib.optionalString (w.generatorUrl != null) ''

      # Fallback: a third-party generator registers from abroad and hands the profile back.
      # curl follows HTTPS_PROXY when it is set.
      generate() {
        body=$(${pkgs.curl}/bin/curl -fsS --max-time 60 --proto =https --proto-redir =https -A proxy-suite \
          ${lib.escapeShellArg w.generatorUrl}) || return 1
        case "$body" in
          "[Interface]"*) printf '%s\n' "$body" ;;
          *) ${pkgs.jq}/bin/jq -er '.content | @base64d' <<< "$body" ;;
        esac > wgcf-profile.conf.tmp || { rm -f wgcf-profile.conf.tmp; return 1; }
        grep -q '^PrivateKey' wgcf-profile.conf.tmp || { rm -f wgcf-profile.conf.tmp; return 1; }
        mv wgcf-profile.conf.tmp wgcf-profile.conf
      }
    ''}
    ${
      let
        fallbacks = lib.optionalString (w.generatorUrl != null) " || generate";
      in
      if cfg.proxy.enable then
        ''
          # The API is blocked in some countries, so the local proxy goes first. It may
          # still be coming up, as when a switch restarts it alongside this unit.
          for _ in {1..30}; do
            (exec 3<>/dev/tcp/${host}/${toString listener.port}) 2>/dev/null && break
            sleep 1
          done
          userinfo=
          ${userinfo}
          # socks5h: the proxy resolves the name, curl's (generate) as well as wgcf's.
          proxied() {
            HTTPS_PROXY="socks5h://''${userinfo}${hostPart}:${toString listener.port}" "$@"
          }
          ${
            # Direct, as the service user: past the kill switch (killSwitch.directFallbacks).
            if derived.killSwitchEnabled && !cfg.killSwitch.directFallbacks then
              "proxied register${lib.optionalString (w.generatorUrl != null) " || proxied generate"}"
            else
              "proxied register || register${fallbacks}${
                lib.optionalString (w.generatorUrl != null) " || proxied generate"
              }"
          }
        ''
      else
        "register${fallbacks}"
    }
  '';

  inherit
    (import ./wg-tunnel.nix {
      inherit
        lib
        pkgs
        cfg
        derived
        ;
    })
    mkTunnel
    ;
  viaAmneziaWg = builtins.elem w.asOutbound [
    "userspace"
    "interface"
  ];
  deviceTags = map (d: d.tag) w.devices;

  # warp.reregister: when proxy-suite-outbound-groups has had every device down for `after`
  # minutes, the one down longest gets a new wgcf account through its own registration unit.
  rr = w.reregister;
  reregisterEnabled = rr.enable && w.grouped && w.asOutbound != null && w.autoRegister;
  reregisterDevices = lib.filter (d: d.autoRegister) w.devices;
  # What reads a device's profile as it starts, and so has to start again for a new one.
  profileReaders =
    d:
    lib.optional (w.asAmneziaWg || viaAmneziaWg) "proxy-suite-awg-${d.tag}.service"
    ++ lib.optional (w.asOutbound == "singBox") "${d.tunnelUnit}.service";
  inherit (derived.constants) systemctl;
  coreutils = "${pkgs.coreutils}/bin";
  registrationFiles = "wgcf-account.toml wgcf-profile.conf";
  reregisterScript = pkgs.writeShellScript "proxy-suite-warp-reregister" ''
    set -euo pipefail
    state=${lib.escapeShellArg "${derived.constants.runtimeDir}/proxy-suite-outbound-groups/groups-state.json"}
    stamp="$STATE_DIRECTORY/last"
    now=$(${coreutils}/date +%s)
    [[ -r $state ]] || exit 0

    last=0
    [[ -s $stamp ]] && read -r last < "$stamp" || true
    [[ $last =~ ^[0-9]+$ ]] || last=0
    (( now - last >= ${toString (rr.interval * 60)} )) || exit 0

    # "<tag> <minutes every device has been down>", or nothing: a device up or unknown, or a
    # watcher that has not written for five minutes (stopped, or the proxy with it).
    pick=$(${pkgs.jq}/bin/jq -r --argjson now "$now" --argjson after ${toString (rr.after * 60)} \
      --argjson tags ${lib.escapeShellArg (builtins.toJSON deviceTags)} \
      --argjson own ${lib.escapeShellArg (builtins.toJSON (map (d: d.tag) reregisterDevices))} '
        (.members // {}) as $m
        | select($now - (.updated // 0) < 300)
        | select(all($tags[]; $m[.].up == false))
        | ($now - ([$tags[] | $m[.].since // $now] | max)) as $down
        | select($down >= $after)
        | "\([$own[] | {tag: ., since: ($m[.].since // $now)}] | min_by(.since) | .tag) \($down / 60 | floor)"
      ' "$state" 2>/dev/null) || exit 0
    [[ -n $pick ]] || exit 0
    read -r tag minutes <<< "$pick"

    case $tag in
    ${lib.concatMapStrings (d: ''
      ${lib.escapeShellArg d.tag})
          dir=${lib.escapeShellArg "${derived.constants.stateDir}/${d.stateSubdir}"}
          unit=${lib.escapeShellArg "${d.registerUnit}.service"}
          readers=(${lib.escapeShellArgs (profileReaders d)})
          ;;
    '') reregisterDevices}
      *) exit 0 ;;
    esac

    echo "proxy-suite: every WARP device has been down for $minutes minutes; registering $tag anew" >&2
    # Before trying: a failed registration counts towards the interval as well.
    printf '%s\n' "$now" > "$stamp"
    cd -- "$dir"
    # Renames only: a symlink left in the service user's directory is moved, never followed.
    for f in ${registrationFiles}; do
      if [[ -e $f || -L $f ]]; then ${coreutils}/mv -fT -- "$f" "$f.previous"; fi
    done
    ${systemctl} restart "$unit"
    for _ in {1..60}; do
      [[ -s wgcf-profile.conf ]] && break
      ${coreutils}/sleep 5
    done
    if [[ ! -s wgcf-profile.conf ]]; then
      echo "proxy-suite: WARP device $tag did not register within five minutes; it keeps its previous registration" >&2
      ${systemctl} stop "$unit"
      for f in ${registrationFiles}; do
        if [[ -e $f.previous || -L $f.previous ]]; then ${coreutils}/mv -fT -- "$f.previous" "$f"; fi
      done
      # Finds the profile there and is done at once.
      ${systemctl} start "$unit"
      exit 1
    fi
    if (( ''${#readers[@]} )); then ${systemctl} try-restart "''${readers[@]}"; fi
    echo "proxy-suite: WARP device $tag registered anew; the previous registration is kept as *.previous in $dir" >&2
  '';
in
{
  # One AmneziaWG profile per device, named after it.
  services.proxy-suite.amneziaWg.profiles = lib.mkIf (w.asAmneziaWg || viaAmneziaWg) (
    lib.listToAttrs (
      map (
        d:
        lib.nameValuePair d.tag {
          configFile = d.profilePath;
          inherit (d) endpoint;
          inherit (w) domainStrategy;
          obfuscationDefaults = w.obfuscation;
          inherit (d) endpointCandidates;
          asOutbound = lib.mkIf viaAmneziaWg w.asOutbound;
          autostart = lib.mkIf w.autostart true;
        }
      ) w.devices
    )
  );

  # Several devices: "warp" picks among them, so whatever names "warp" fails over.
  services.proxy-suite.proxy.groups = lib.mkIf (w.grouped && w.asOutbound != null) {
    warp = {
      outbounds = lib.mkDefault deviceTags;
      strategy = lib.mkDefault w.group.strategy;
      failback = lib.mkDefault w.group.failback;
    };
  };

  services.proxy-suite.internal.timers = lib.mkIf reregisterEnabled {
    proxy-suite-warp-reregister = {
      description = "proxy-suite - check whether every WARP device is down";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnActiveSec = "5min";
        OnUnitActiveSec = "5min";
      };
    };
  };

  services.proxy-suite.internal.services = lib.mkMerge (
    lib.optional reregisterEnabled {
      proxy-suite-warp-reregister = {
        description = "proxy-suite - register a WARP device anew when every one has been down a while";
        after = [ "proxy-suite-outbound-groups.service" ];
        serviceConfig = {
          Type = "oneshot";
          ExecStart = reregisterScript;
          # Waits up to five minutes for the registration, and as long again to fall back.
          TimeoutStartSec = "15min";
          StateDirectory = "proxy-suite/warp-reregister";
          StateDirectoryMode = "0700";
          UMask = "0077";
          NoNewPrivileges = true;
          PrivateTmp = true;
          ProtectSystem = "full";
          ProtectHome = true;
          ProtectClock = true;
          ProtectHostname = true;
          ProtectKernelLogs = true;
          ProtectKernelModules = true;
          RestrictRealtime = true;
          RestrictSUIDSGID = true;
          LockPersonality = true;
        };
      };
    }
    ++ map (
      d:
      lib.mkMerge [
        (lib.mkIf (w.asOutbound == "singBox") {
          ${d.tunnelUnit} = mkTunnel {
            description = "proxy-suite - Cloudflare WARP tunnel behind the ${d.tag} outbound";
            unit = d.tunnelUnit;
            inherit (d) tag;
            profile = ''
              profile=${lib.escapeShellArg d.profilePath}
              if [ ! -s "$profile" ]; then
                echo "proxy-suite: waiting for the WARP profile at $profile" >&2
                until [ -s "$profile" ]; do sleep 5; done
              fi
              # Root reads a profile in the service user's directory through no symlink, FIFO or endless
              # file; one in a directory of root's (a secret's symlink) as it is.
              if [ "$(${pkgs.coreutils}/bin/stat -L -c %u -- "$(${pkgs.coreutils}/bin/dirname -- "$profile")")" != 0 ]; then
                (umask 077 && ${pkgs.coreutils}/bin/dd if="$profile" iflag=nofollow,nonblock bs=65536 count=1 status=none \
                  > "$RUNTIME_DIRECTORY/warp-profile.conf") || {
                  echo "proxy-suite: the WARP profile at $profile is not a regular file" >&2
                  exit 1
                }
                profile="$RUNTIME_DIRECTORY/warp-profile.conf"
              fi
            '';
            inherit (d)
              tunnelPort
              directPort
              endpoint
              endpointCandidates
              ;
            inherit (w) domainStrategy;
          };
        })

        (lib.mkIf d.autoRegister {
          ${d.registerUnit} = {
            description = "proxy-suite - register the Cloudflare WARP device ${d.tag} with wgcf";
            after = [ "network-online.target" ] ++ lib.optional cfg.proxy.enable "proxy-suite-socks.service";
            wants = [ "network-online.target" ];
            wantedBy = [ "multi-user.target" ];
            path = [ pkgs.wgcf ];
            # Retried until it registers. Not a oneshot: a slow or failed registration must not
            # hold up or fail a switch.
            startLimitIntervalSec = 0;
            # Its direct lookups work under the kill switch: a global WARP profile waits on it.
            # Through the proxy, wgcf hands the name over.
            serviceConfig =
              unprivilegedServiceConfig [ ]
              // lib.optionalAttrs (!cfg.proxy.enable || cfg.killSwitch.directFallbacks) (
                derived.constants.killSwitchOwnLookups pkgs
              )
              // {
                Type = "simple";
                RemainAfterExit = true;
                Restart = "on-failure";
                RestartSec = 30;
                StateDirectory = "proxy-suite/${d.stateSubdir}";
                StateDirectoryMode = "0700";
                WorkingDirectory = "${derived.constants.stateDir}/${d.stateSubdir}";
                UMask = "0077";
                LoadCredential = lib.optional (
                  cfg.proxy.enable && withProxyAuth
                ) "proxy-password:${passwordSource}";
                ExecStart = registerScript;
              };
          };

          # Only pulls registration in: a simple unit gives the profile no ordering guarantee.
          "proxy-suite-awg-${d.tag}" = lib.mkIf (w.asAmneziaWg || viaAmneziaWg) (
            {
              wants = [ "${d.registerUnit}.service" ];
            }
            # So a global profile, a oneshot that reads the profile as it starts (at boot,
            # ahead of the registration), tries again until it is there; an outbound does already.
            // lib.optionalAttrs (!viaAmneziaWg) {
              startLimitIntervalSec = 0;
              serviceConfig = {
                Restart = "on-failure";
                RestartSec = 30;
              };
            }
          );
        })
      ]
    ) w.devices
  );
}
