# Additive, opt-in transport only; removing this option leaves health probes unchanged.
{ lib, ... }:
{
  options.services.proxy-suite.proxy.scopedProbes = {
    enable = lib.mkEnableOption "authenticated scoped candidate probes" // {
      description = ''
        Add a separate loopback HTTP listener for per-candidate HTTPS probes on pure Xray.
        The listener only routes TCP port 443, rejects private IP destinations and never
        changes the active selector. Domain and redirect validation belongs to the probe
        client. Credentials have the same access scopes as the restricted health listener.
        On sing-box/hybrid, scoped probes reuse autoProxy's existing per-exit listeners
        when autoProxy is enabled; this option does not enable or change autoProxy.
      '';
    };
    port = lib.mkOption {
      type = lib.types.port;
      default = 18536;
      description = "Loopback HTTP port for pure-Xray scoped probes; must not overlap another listener.";
    };
  };
}
