"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Tesla HW1: pass the rack's EPAS_sysStatus to the AP1 ECU with EAC_ACTIVE shown as EAC_AVAILABLE.

When openpilot steers, the rack reports EAC_ACTIVE and the AP1 ECU takes that as its own lane keeping being
on: a side collision warning then becomes a "Take Over Immediately" alarm with the car centred in its lane.
Each real frame is copied once, right after it arrives, with the checksum redone. The panda stops forwarding
the real frame only while these copies keep coming, and only lets through a copy of one of the last two real
frames with at most EAC_ACTIVE changed to EAC_AVAILABLE. While the ECU steers itself (Autopark, its lane
keeping) the copy is exact.
"""
from opendbc.car.can_definitions import CanData
from opendbc.car.tesla.values import CANBUS

EPAS_SYS_STATUS_ADDR = 0x370
EAC_AVAILABLE = 1
EAC_ACTIVE = 2


def epas_checksum(dat: bytes | bytearray) -> int:
  return (sum(dat[:7]) + (EPAS_SYS_STATUS_ADDR & 0xFF) + (EPAS_SYS_STATUS_ADDR >> 8)) & 0xFF


class EpasStatusRelay:
  def __init__(self, packer):
    self.packer = packer
    self.last_real_ts = 0

  def create_copy(self, epas_sys_status: dict[str, float], hide_active: bool) -> CanData:
    values = dict(epas_sys_status)
    if hide_active and int(values["EPAS_eacStatus"]) == EAC_ACTIVE:
      values["EPAS_eacStatus"] = EAC_AVAILABLE
    dat = bytearray(self.packer.make_can_msg("EPAS_sysStatus", CANBUS.autopilot_party, values)[1])
    dat[7] = epas_checksum(dat)
    return CanData(EPAS_SYS_STATUS_ADDR, bytes(dat), CANBUS.autopilot_party)

  def update(self, CS) -> list[CanData]:
    real_ts = CS.epas_sys_status_ts
    if real_ts == 0 or real_ts == self.last_real_ts:
      return []  # this runs at 100Hz, the rack sends at 25Hz: one copy per real frame
    self.last_real_ts = real_ts
    stock_steering = CS.autopark or CS.out.stockLkas
    return [self.create_copy(CS.epas_sys_status, not stock_steering)]
