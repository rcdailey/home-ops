# Name ports for the Printer Flex Mini

- **Date:** 2026-12-10
- **Change:** Renamed the switch ports for the new Printer Flex Mini and its clients, and returned
  the Dream Machine Pro port that `mare` used to occupy to controller defaults.

## Reason

The cable to the printer area moved from Dream Machine Pro port 3 to Switch Pro 48 port 42. It now
feeds a new USW Flex Mini (Printer Flex Mini) that connects the Brother printer and `mare`, a
Raspberry Pi that drives the scanner. The `UnifiPortMissingSpeedLabel` alert in
`kubernetes/apps/observability/vmrules/unifi-alerts.yaml` fires for any linked port whose name does
not end in a speed suffix, so the new links needed `<Description>-<Speed>` names. The uplink names
match the other Flex Minis.

## Change

| Device            | Port | Before    | After            |
| ----------------- | ---- | --------- | ---------------- |
| Switch Pro 48     | 42   | `Port 42` | `PrinterFlex-1G` |
| Printer Flex Mini | 1    | `Port 1`  | `Switch48-AUTO`  |
| Printer Flex Mini | 2    | `Port 2`  | `Printer-1G`     |
| Printer Flex Mini | 3    | `Port 3`  | `Mare-1G`        |
| Dream Machine Pro | 3    | `Mare-1G` | `Port 3`         |

```sh
unifly devices port-set "Switch Pro 48" 42 --name PrinterFlex-1G
unifly devices port-set "Printer Flex Mini" 1 --name Switch48-AUTO
unifly devices port-set "Printer Flex Mini" 2 --name Printer-1G
unifly devices port-set "Printer Flex Mini" 3 --name Mare-1G
unifly devices port-set "Dream Machine Pro" 3 --reset
```

Before the reset, the Dream Machine Pro port 3 override set the name plus all VLANs with native Main
LAN. After the reset the port matches the other unused ports on that device (2, 5, 7), and nothing
is plugged into it.

## Verification and Revert

```sh
unifly devices ports "Switch Pro 48" -o json | jq -r '.[] | select(.index==42) | .name'
unifly devices ports "Printer Flex Mini" -o json | jq -r '.[] | [.index, .name] | @tsv'
unifly devices ports "Dream Machine Pro" -o json | jq -r '.[] | select(.index==3) | .name'
```

Expected: the names in the "After" column.

Revert:

```sh
unifly devices port-set "Switch Pro 48" 42 --name "Port 42"
unifly devices port-set "Printer Flex Mini" 1 --name "Port 1"
unifly devices port-set "Printer Flex Mini" 2 --name "Port 2"
unifly devices port-set "Printer Flex Mini" 3 --name "Port 3"
unifly devices port-set "Dream Machine Pro" 3 --name Mare-1G
```
