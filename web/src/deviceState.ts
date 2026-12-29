import type { Device, DeviceState } from "./models";

export function deviceState(device: Device): DeviceState | "unpaired" {
  if (!device.enabled) return "revoked";
  // Older servers did not distinguish unused codes from expired invitations.
  return device.state ?? (device.last_seen != null ? "paired" : "unpaired");
}
