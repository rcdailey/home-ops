# Allow internet access for the UNVR on the Cameras network

- **Date:** 2026-12-14
- **Change:** Added the firewall policy "Allow Internet for UNVR" (source IP `192.168.5.2`,
  destination zone External, IPv4) and ordered it above "Block Internet for Camera VLAN".

## Reason

UniFi Protect push notifications reached phones 30 to 90 seconds late. The UNVR (`Eye-of-Sauron`)
has two ports: the 10G port on the Cameras network (`192.168.5.2`, fixed IP, Switch Pro 48 port 52)
and the 1G port on the Main LAN (`192.168.1.206`). DHCP gives both a default route at the same
metric, and the UNVR sends internet traffic through the Cameras gateway first. The "Block Internet
for Camera VLAN" policy dropped that traffic, so each outbound connection waited for TCP connect
timeouts before succeeding through the other route or failing.

Before sending a push, Protect uploads the snapshot thumbnail to an AWS S3 bucket. That upload
failed with `connect ETIMEDOUT` on almost every notification, and the push went out only after the
failure, without the image. Evidence from the UNVR before the change:

- From the Cameras port, HTTPS to `www.google.com` timed out (3 of 3) and pings to `1.1.1.1` lost 5
  of 5. The Main LAN port connected in about 0.1 s.
- `/srv/unifi-protect/logs/notifications.push.log` showed a median send time of 32.7 s over the
  previous 7 days (88 of 101 pushes over 5 s, maximum 90 s).
- The share of pushes over 5 s rose from about 10% (July to October) to 47% in early November and
  90% in December. UniFi OS 6.0 was installed on the UNVR on 2026-11-01; it may have changed which
  default route the UNVR prefers, but that is not confirmed.

The policy allows only the UNVR's address, so cameras on the Cameras network remain blocked from the
internet.

## Verification and Revert

```sh
unifly firewall policies list -a -o json \
  | jq -r '.[] | select(.name | test("UNVR|Camera VLAN")) | [.index, .name, .enabled] | @tsv'
ssh root@192.168.5.2 \
  'curl -s -o /dev/null -m 20 --interface enp0s2 -w "%{time_connect}\n" https://www.google.com/'
```

Expected: "Allow Internet for UNVR" has a lower index than "Block Internet for Camera VLAN", and the
connect time is under 1 s. New lines in `/srv/unifi-protect/logs/notifications.push.log` report
"Sent push notifications" in about 1 s instead of tens of seconds.

Revert:

```sh
unifly firewall policies delete 62a9fd6b-caf5-41b6-8754-58ce55f897d7
```
