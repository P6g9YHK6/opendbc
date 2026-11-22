import re
import unittest
from types import SimpleNamespace

from opendbc.car import gen_empty_fingerprint
from opendbc.car.structs import CarParams, CarParamsSP, CarState, CarStateSP as CarStateSP_
from opendbc.car.tesla.interface import CarInterface
from opendbc.car.tesla.fingerprints import FW_VERSIONS
from opendbc.car.tesla.radar_interface import RADAR_START_ADDR
from opendbc.car.tesla.values import CAR, LEGACY_CARS, TeslaSafetyFlags
from opendbc.sunnypilot.car.tesla.carstate_ext import CarStateExt
from opendbc.sunnypilot.car.tesla.values import TeslaFlagsSP, TeslaSafetyFlagsSP

Ecu = CarParams.Ecu

# Fields prefixed unknown_* we observe structurally but don't know the meaning of.
# Only `platform` has evidence-backed semantic meaning (matches car_model in FW_VERSIONS).
#
# unknown_prefix is everything before the comma; we don't split it because we don't know what its
# parts mean, but observed shape is: <family>_<package>_<triplet> (<build>), e.g.
#   TeMYG4 _ Main     _ 0.0.0 (78)     or     TeM3 _ SP_XP002p2 _ 0.0.0 (23)
#   family   package    triplet build           family  package    triplet build
#
# After the comma, the version string decomposes into:
#   platform             : E/Y/X = car model (Model 3 / Y / X). The only field with known meaning.
#   variant_code         : differentiator WITHIN a platform — hardware/trim/calibration bits packed
#                          into <digit?><letters?><3-digit series>, e.g. '4HP015', '4003', 'L014',
#                          'PR003'. We don't fully know what the parts mean individually, but the
#                          whole string identifies a specific variant within the car model.
#   software_major/minor : numeric components after the first '.' — conventional release numbers.
#                          minor is optional (e.g. 'E4S014.27' has no minor).
#
# Suspected (not confirmed): for M3/MY, `TeM3_*` outer + no-leading-digit variant_code == HW3, and
# `TeMYG4_*` outer + leading-'4' variant_code == HW4 (the 'G4' in TeMYG4 likely denotes Gen 4).
#
# Example full parse of 'TeMYG4_Main_0.0.0 (78),E4HP015.05.0':
#   unknown_prefix='TeMYG4_Main_0.0.0 (78)'
#   platform=E  variant_code=4HP015  software_major=05  software_minor=0
FW_RE = re.compile(
  rb'^(?P<unknown_prefix>.+),' +
  rb'(?P<platform>[EYX])' +
  rb'(?P<variant_code>\d?[A-Z]*\d{3})' +
  rb'\.(?P<software_major>\d+)' +
  rb'(?:\.(?P<software_minor>\d+))?$'
)

PLATFORM_TO_CAR = {
  b'E': CAR.TESLA_MODEL_3,
  b'Y': CAR.TESLA_MODEL_Y,
  b'X': CAR.TESLA_MODEL_X,
}


class TestTeslaFingerprint(unittest.TestCase):
  def test_fw_platform_code(self):
    # Every EPS FW must parse and its platform letter must match the car it's filed under.
    # Legacy (HW1/HW2/HW3) EPS FW is raw/binary, not the modern comma-separated format below.
    # TESLA_MODEL_S uses its own 'S'-prefixed FW convention (e.g. 'SPP003.6.0'), outside the
    # E/Y/X platform-letter scheme this regex validates for the cars upstream defines.
    for car_model, ecus in FW_VERSIONS.items():
      if car_model in LEGACY_CARS or car_model == CAR.TESLA_MODEL_S:
        continue
      for fw in ecus.get((Ecu.eps, 0x730, None), []):
        m = FW_RE.match(fw)

        assert m is not None, f"Unparsable FW: {fw}"
        assert PLATFORM_TO_CAR[m['platform']] == car_model, f"Platform letter {m['platform']!r} != {car_model.value}: {fw}"

  def test_radar_detection(self):
    # Test radar availability detection for cars with radar DBC defined
    for radar in (True, False):
      fingerprint = gen_empty_fingerprint()
      if radar:
        fingerprint[1][RADAR_START_ADDR] = 8
      CP = CarInterface.get_params(CAR.TESLA_MODEL_3, fingerprint, [], False, False, False)
      assert CP.radarUnavailable != radar

  def test_no_radar_car(self):
    # Model X doesn't have radar DBC defined, should always be unavailable
    for radar in (True, False):
      fingerprint = gen_empty_fingerprint()
      if radar:
        fingerprint[1][RADAR_START_ADDR] = 8
      CP = CarInterface.get_params(CAR.TESLA_MODEL_X, fingerprint, [], False, False, False)
      assert CP.radarUnavailable  # Always unavailable since no radar DBC


class TestMadsStalk(unittest.TestCase):
  def _params_sp(self, candidate, seen_addrs):
    fingerprint = gen_empty_fingerprint()
    fingerprint[0] = {addr: 8 for addr in seen_addrs}
    CP = CarInterface.get_non_essential_params(candidate)
    return CarInterface._get_params_sp(CP, CarParamsSP(), candidate, fingerprint, [], False, False, False)

  def test_flag_only_on_hw1(self):
    for candidate, addrs, expected in ((CAR.TESLA_MODEL_S_HW1, {0x45}, True), (CAR.TESLA_MODEL_X_HW1, {0x45}, True),
                                       (CAR.TESLA_MODEL_S_HW1, set(), True), (CAR.TESLA_MODEL_S_HW2, {0x45}, False),
                                       (CAR.TESLA_MODEL_Y, {0x45}, False)):
      with self.subTest(candidate=candidate, addrs=addrs):
        ret = self._params_sp(candidate, addrs)
        self.assertEqual(expected, bool(ret.flags & TeslaFlagsSP.MADS_STALK))
        self.assertEqual(expected, bool(ret.safetyParam & TeslaSafetyFlagsSP.MADS_STALK))

  def test_button_events(self):
    CP_SP = CarParamsSP()
    CP_SP.flags = TeslaFlagsSP.MADS_STALK.value
    ext = CarStateExt(CarParams(), CP_SP)

    def step(lever, cruise_enabled=False):
      ret = CarState()
      ret.cruiseState.enabled = cruise_enabled
      parser = SimpleNamespace(vl={"STW_ACTN_RQ": {"SpdCtrlLvr_Stat": lever}})
      ext.update_mads_stalk(ret, parser)
      return [(be.type, be.pressed) for be in ret.buttonEvents]

    lkas = CarState.ButtonEvent.Type.lkas
    self.assertEqual([], step(0))
    self.assertEqual([(lkas, True)], step(1))
    self.assertEqual([], step(1))
    self.assertEqual([(lkas, False)], step(0))

    # a push that cancels cruise is not a toggle, even once cruise drops with the stalk held
    self.assertEqual([], step(1, cruise_enabled=True))
    self.assertEqual([], step(1, cruise_enabled=False))
    self.assertEqual([], step(0))
    self.assertEqual([(lkas, True)], step(1))
    self.assertEqual([(lkas, False)], step(0))

    # pull and speed up/down are not toggles
    for lever in (2, 4, 8, 16, 32):
      self.assertEqual([], step(lever))


class TestHW1Longitudinal(unittest.TestCase):
  def _params(self, candidate, alpha_long):
    return CarInterface.get_params(candidate, gen_empty_fingerprint(), [], alpha_long, False, False)

  def test_hw1_follows_alpha_long_toggle(self):
    for candidate in (CAR.TESLA_MODEL_S_HW1, CAR.TESLA_MODEL_X_HW1):
      for alpha_long in (True, False):
        with self.subTest(candidate=candidate, alpha_long=alpha_long):
          CP = self._params(candidate, alpha_long)
          self.assertTrue(CP.alphaLongitudinalAvailable)
          self.assertEqual(alpha_long, CP.openpilotLongitudinalControl)
          self.assertEqual(alpha_long, bool(CP.safetyConfigs[0].safetyParam & TeslaSafetyFlags.LONG_CONTROL))

  def test_other_legacy_cars_stay_openpilot_long(self):
    for candidate in (CAR.TESLA_MODEL_S_HW2, CAR.TESLA_MODEL_S_HW3, CAR.TESLA_MODEL_X_HW2):
      self.assertTrue(self._params(candidate, False).openpilotLongitudinalControl)


class TestCarGps(unittest.TestCase):
  NOW = 100_000_000_000
  LAT, LON = 46.5, 6.5

  def _parser(self, position_age=0.5, heading_age=0.5, lat=LAT, lon=LON):
    def ts(age):
      return 0 if age is None else self.NOW - int(age * 1e9)
    return SimpleNamespace(_last_update_nanos=self.NOW,
                           ts_nanos={"MCU_locationStatus": {"MCU_latitude": ts(position_age)}, "UI_gpsVehicleSpeed": {"UI_gpsVehicleHeading": ts(heading_age)}},
                           vl={"MCU_locationStatus": {"MCU_latitude": lat, "MCU_longitude": lon, "MCU_gpsAccuracy": 3.2},
                               "UI_gpsVehicleSpeed": {"UI_gpsVehicleHeading": 123.5}})

  def _update(self, **kwargs):
    ret_sp = CarStateSP_()
    CarStateExt.update_car_gps(ret_sp, self._parser(**kwargs))
    return ret_sp

  def test_fresh_position(self):
    ret = self._update()
    self.assertTrue(ret.carGpsValid)
    self.assertEqual((self.LAT, self.LON, 123.5, 3.2), (ret.carGpsLatitude, ret.carGpsLongitude, ret.carGpsBearing, ret.carGpsAccuracy))

  def test_position_rejected(self):
    for kwargs in ({"position_age": None}, {"position_age": 3.5}, {"lat": 0., "lon": 0.}, {"lat": 134.2}, {"lon": 268.4}):
      with self.subTest(**kwargs):
        self.assertFalse(self._update(**kwargs).carGpsValid)

  def test_stale_heading_keeps_position(self):
    for age in (None, 3.5):
      with self.subTest(age=age):
        ret = self._update(heading_age=age)
        self.assertTrue(ret.carGpsValid)
        self.assertEqual(-1., ret.carGpsBearing)

  def test_chassis_messages_only_on_hw1(self):
    for candidate, count in ((CAR.TESLA_MODEL_S_HW1, 2), (CAR.TESLA_MODEL_X_HW1, 2), (CAR.TESLA_MODEL_S_HW2, 0)):
      self.assertEqual(count, len(CarStateExt.get_chassis_messages(CarInterface.get_non_essential_params(candidate))))


class TestHw1SpeedLimit(unittest.TestCase):
  NOW = 100_000_000_000

  def _limit(self, value, units="KPH", age=0.5):
    cp = SimpleNamespace(_last_update_nanos=self.NOW,
                         ts_nanos={"AutopilotStatus": {"DAS_fusedSpeedLimit": 0 if age is None else self.NOW - int(age * 1e9)}},
                         vl={"AutopilotStatus": {"DAS_fusedSpeedLimit": value}})
    return CarStateExt.hw1_speed_limit(cp, units)

  def test_signs(self):
    self.assertAlmostEqual(80 / 3.6, self._limit(80.), places=4)
    self.assertAlmostEqual(120 / 3.6, self._limit(120.), places=4)
    self.assertAlmostEqual(65 * 0.44704, self._limit(65., "MPH"), places=4)

  def test_no_limit(self):
    # NONE (raw 31, 155 scaled), UNKNOWN_SNA (0), the 5 sent while nothing is known, stale, unknown units
    for kwargs in ({"value": 155.}, {"value": 0.}, {"value": 5.}, {"value": 80., "age": 3.5}, {"value": 80., "age": None},
                   {"value": 80., "units": None}):
      with self.subTest(**kwargs):
        self.assertEqual(0., self._limit(**kwargs))

  def test_ap_party_message_only_on_hw1(self):
    for candidate, count in ((CAR.TESLA_MODEL_S_HW1, 1), (CAR.TESLA_MODEL_X_HW1, 1), (CAR.TESLA_MODEL_S_HW2, 0)):
      self.assertEqual(count, len(CarStateExt.get_ap_party_messages(CarInterface.get_non_essential_params(candidate))))
