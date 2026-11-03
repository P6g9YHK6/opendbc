"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
from enum import StrEnum

from opendbc.car import Bus, create_button_events, structs
from opendbc.can.parser import CANParser
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.tesla.values import DBC, CANBUS
from opendbc.sunnypilot.car.tesla.values import TeslaFlagsSP

ButtonType = structs.CarState.ButtonEvent.Type

STALK_FWD = 1  # STW_ACTN_RQ.SpdCtrlLvr_Stat


class CarStateExt:
  def __init__(self, CP: structs.CarParams, CP_SP: structs.CarParamsSP):
    self.CP = CP
    self.CP_SP = CP_SP

    self.active_touch_points = 0
    self.stalk_fwd_prev = False
    self.mads_stalk_pressed = False

  def update_mads_stalk(self, ret: structs.CarState, cp_chassis: CANParser) -> None:
    # Must match the panda (tesla_legacy.h): only a fresh push while cruise is not engaged counts, so
    # the push that cancels cruise doesn't also toggle MADS once cruise drops with the stalk still held.
    stalk_fwd = cp_chassis.vl["STW_ACTN_RQ"]["SpdCtrlLvr_Stat"] == STALK_FWD
    prev_pressed = self.mads_stalk_pressed
    if not stalk_fwd:
      self.mads_stalk_pressed = False
    elif not self.stalk_fwd_prev and not ret.cruiseState.enabled:
      self.mads_stalk_pressed = True
    self.stalk_fwd_prev = stalk_fwd

    ret.buttonEvents = [*create_button_events(self.mads_stalk_pressed, prev_pressed, {True: ButtonType.lkas})]

  def update(self, ret: structs.CarState, ret_sp: structs.CarStateSP, can_parsers: dict[StrEnum, CANParser]) -> None:
    if self.CP_SP.flags & TeslaFlagsSP.HAS_VEHICLE_BUS:
      cp_adas = can_parsers[Bus.adas]

      prev_active_touch_points = self.active_touch_points
      self.active_touch_points = int(cp_adas.vl["UI_status2"]["UI_activeTouchPoints"])

      finger_count = None
      if self.CP_SP.flags & TeslaFlagsSP.MADS_SCREEN_BUTTON_3_FINGER:
        finger_count = 3
      elif self.CP_SP.flags & TeslaFlagsSP.MADS_SCREEN_BUTTON_4_FINGER:
        finger_count = 4
      elif self.CP_SP.flags & TeslaFlagsSP.MADS_SCREEN_BUTTON_5_FINGER:
        finger_count = 5

      if finger_count is not None:
        ret.buttonEvents = [*create_button_events(self.active_touch_points, prev_active_touch_points,
                                                  {finger_count: ButtonType.lkas})]

    if self.CP_SP.flags & TeslaFlagsSP.MADS_STALK:
      self.update_mads_stalk(ret, can_parsers[Bus.chassis])

    cp_party = can_parsers[Bus.party]

    cp_ap_party = can_parsers[Bus.ap_party]

    speed_units = self.can_define.dv["DI_state"]["DI_speedUnits"].get(int(cp_party.vl["DI_state"]["DI_speedUnits"]), None)
    try:
      speed_limit = cp_ap_party.vl["DAS_status"]["DAS_fusedSpeedLimit"]
      if self.can_define.dv["DAS_status"]["DAS_fusedSpeedLimit"].get(int(speed_limit), None) in ["NONE", "UNKNOWN_SNA"]:
        ret_sp.speedLimit = 0
      else:
        if speed_units == "KPH":
          ret_sp.speedLimit = speed_limit * CV.KPH_TO_MS
        elif speed_units == "MPH":
          ret_sp.speedLimit = speed_limit * CV.MPH_TO_MS
    except (AssertionError, KeyError):
      pass

  @staticmethod
  def get_parser(CP: structs.CarParams, CP_SP: structs.CarParamsSP) -> dict[StrEnum, CANParser]:
    messages = {}

    if CP_SP.flags & TeslaFlagsSP.HAS_VEHICLE_BUS:
      messages[Bus.adas] = CANParser(DBC[CP.carFingerprint][Bus.adas], [], CANBUS.vehicle)

    return messages
