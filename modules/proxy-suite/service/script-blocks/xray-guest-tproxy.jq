# Run after route-mode and pin rendering so the guest never sees host DNS, sniffing or direct rules.
def guest_rule($in; $tag): {type: "field", inboundTag: [$in], outboundTag: $tag};
def guest_inbound($tag; $port; $settings):
  {tag: $tag, protocol: "tunnel", listen: "127.0.0.1", port: $port, settings: $settings};

# Only actual proxy protocols qualify, not freedom, loopback, or a missing pin.
(if any(.outbounds[]; .tag == $exit and
    (.protocol | IN("vless", "vmess", "trojan", "shadowsocks", "hysteria")))
 then $exit else "block" end) as $target
| .inbounds += [
    (guest_inbound("libvirt-guest-in"; $port; {allowedNetwork: "tcp,udp", followRedirect: true})
     + {streamSettings: {sockopt: {tproxy: "tproxy"}}}),
    guest_inbound("libvirt-guest-dns-in"; $port + 1;
      {address: $resolver, port: $resolver_port, allowedNetwork: "tcp"})
  ]
| .outbounds += [{tag: "libvirt-guest-dns", protocol: "dns", settings: {
    address: "127.0.0.1", port: $port + 1, network: "tcp", rules: [{action: "direct"}]
  }}]
| .routing.rules = [
    (guest_rule("libvirt-guest-in"; "libvirt-guest-dns") + {port: "53", network: "tcp,udp"}),
    guest_rule("libvirt-guest-dns-in"; $target),
    guest_rule("libvirt-guest-in"; $target)
  ] + .routing.rules
