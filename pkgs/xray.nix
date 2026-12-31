# Xray-core ahead of nixpkgs, which still ships 26.3.27. From 26.9.8 its go.mod
# asks for Go 1.27, so the builder is swapped along with the source. Steps
# aside once nixpkgs has caught up; the patch stays.
#
# The patch marks an outbound's sockets by the level of the inbound user they dial for
# (inbounds.manager's speed limits); passthru.userLevelMark says it is in.
{ pkgs }:

let
  inherit (pkgs) lib;
  version = "26.11.9";
  base =
    if lib.versionAtLeast pkgs.xray.version version then
      pkgs.xray
    else
      (pkgs.xray.override (
        args: lib.optionalAttrs (args ? buildGo126Module) { buildGo126Module = pkgs.buildGo127Module; }
      )).overrideAttrs
        (
          finalAttrs: _: {
            inherit version;
            src = pkgs.fetchFromGitHub {
              owner = "XTLS";
              repo = "Xray-core";
              rev = "v${finalAttrs.version}";
              hash = "sha256-1XxY2RnbDY2WrCPpsr/jfx1cFIxcBdx2IDGM3ow9MXc=";
            };
            vendorHash = "sha256-67Z5i14wwGBVTiUKzijNUctbNK93n/dpKFpwJZG8ysw=";
          }
        );
in
base.overrideAttrs (old: {
  patches = (old.patches or [ ]) ++ [ ./patches/xray-user-level-mark.patch ];
  postPatch = (old.postPatch or "") + ''
    dialer=transport/internet/system_dialer.go
    sed -i '/^import ($/a\    "google.golang.org/protobuf/proto"' "$dialer"
    # Xray 26.12.22 already imports session.
    if ! grep -Fq '"github.com/xtls/xray-core/common/session"' "$dialer"; then
      sed -i '/^import ($/a\    "github.com/xtls/xray-core/common/session"' "$dialer"
    fi
  '';
  passthru = (old.passthru or { }) // {
    userLevelMark = true;
  };
})
