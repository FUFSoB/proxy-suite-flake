{ lib, ... }:

let
  inherit (lib) mkEnableOption mkOption types;
  inherit (import ./lib.nix { inherit lib; }) addressOrCidrType interfaceType ipv4CidrType;
in
{
  options.services.proxy-suite.proxy.tun = {
    enable = mkEnableOption "global TUN mode";

    interface = mkOption {
      type = interfaceType;
      default = "singtun0";
      description = "TUN interface name.";
    };

    address = mkOption {
      type = ipv4CidrType;
      default = "172.19.0.1/30";
      description = "TUN interface IPv4 address (CIDR).";
    };

    mtu = mkOption {
      type = types.int;
      default = 1400;
      description = "TUN interface MTU.";
    };

    localSubnets = mkOption {
      type = types.listOf addressOrCidrType;
      default = [ ];
      description = "Subnets that skip the TUN, such as your corp VPN, LAN and VM bridges (DNS still goes through it). IPv6 works too.";
      example = [
        "172.16.0.0/12"
        "10.0.0.0/8"
        "192.168.0.0/16"
      ];
    };

    excludeInterfaces = mkOption {
      type = types.listOf interfaceType;
      default = [ ];
      description = ''
        Interfaces whose forwarded traffic skips the TUN, such as a NATed VM's tap that does its
        own routing. Without this, auto_redirect redirects their TCP to a local port, which a
        host firewall dropping input from that interface then kills. Their return path must be
        in `localSubnets` too.
      '';
      example = [ "vm-agent" ];
    };
  };
}
