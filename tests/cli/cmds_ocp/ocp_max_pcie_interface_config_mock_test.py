#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Hardware-free tests for OCP Max PCIe Interface Configuration (FID CBh).

Exercise Get and Set Features, their command fields and output, argument
validation, UUID handling, and controller errors. OCP 2.7 sections 4.15.23
and 4.15.24 define the feature; its Set takes effect after a power cycle.

Usage: python3 ocp_max_pcie_interface_config_mock_test.py <nvme> <mock-lib>
"""
from tests.cli.nvme_mock import (CNS_UUID_LIST, NSID_ALL, OPC_GET_FEATURES,
                                 OPC_SET_FEATURES, SC_INVALID_FIELD, Reply,
                                 main)
from tests.cli.cmds_ocp.ocp_mock_test import (SEL_NAMES, UUID_INDEX,
                                             OCPFeatureController,
                                             OCPFeatureTestBase, OCPUUIDTests)

GET_CMD = 'get-max-pcie-interface-config'
SET_CMD = 'set-max-pcie-interface-config'
SV = 1 << 31
FACTORY_DEFAULT = 1 << 8


class MaxPcieController(OCPFeatureController):
    fid = 0xCB

    def __init__(self, sock_path):
        super().__init__(sock_path)
        self.dword0.update({0: 0x21, 1: 0x32, 2: 0x13})


class MaxPcieTestBase(OCPFeatureTestBase):
    controller_class = MaxPcieController


class TestGetMaxPcie(OCPUUIDTests, MaxPcieTestBase):
    without_uuid = (OPC_GET_FEATURES, GET_CMD)

    def get(self, *args):
        return self.assertOk(self.run_cmd(GET_CMD, *args)).stdout

    def test_selectors_and_default_command_fields(self):
        for sel, name in enumerate(SEL_NAMES):
            with self.subTest(sel=sel):
                printed, cmd = self.get_value(GET_CMD, '--sel', str(sel))
                self.assertEqual(printed, (name, self.server.dword0[sel]))
                self.assertEqual((cmd.sel, cmd.nsid, cmd.uuid_index),
                                 (sel, 0, UUID_INDEX))

    def test_namespace_id(self):
        _, cmd = self.get_value(GET_CMD, '--namespace-id', str(NSID_ALL))
        self.assertEqual(cmd.nsid, NSID_ALL)

    def test_no_uuid_skips_lookup(self):
        self.server.uuid_slot = None
        self.get('--no-uuid')
        self.assertEqual(self.server.identifies(CNS_UUID_LIST), [])
        self.assertEqual(self.only(OPC_GET_FEATURES).uuid_index, 0)

    def test_all_lane_and_speed_encodings(self):
        for lane_code, lanes in enumerate((1, 2, 4, 8)):
            for speed_code, speed in enumerate(range(3, 8)):
                with self.subTest(lanes=lanes, speed=speed):
                    self.server.dword0[0] = (lane_code << 4) | speed_code
                    out = self.get()
                    self.assertIn(f'Max PCIe lanes: x{lanes}', out)
                    self.assertIn(f'Max PCIe speed: Gen {speed}', out)

    def test_reserved_encodings(self):
        self.server.dword0[0] = 0xF5
        out = self.get()
        self.assertIn('Max PCIe lanes: reserved (0xf)', out)
        self.assertIn('Max PCIe speed: reserved (0x5)', out)

    def test_factory_default_takes_precedence_over_lane_and_speed(self):
        self.server.dword0[0] = FACTORY_DEFAULT | 0x32
        out = self.get()
        self.assertIn('Factory Default Revert: set', out)
        self.assertNotIn('Max PCIe lanes:', out)
        self.assertNotIn('Max PCIe speed:', out)

    def test_upper_completion_bits_are_ignored(self):
        self.server.dword0[0] = 0xFFFF0021
        printed, _ = self.get_value(GET_CMD)
        self.assertEqual(printed, ('Current', 0x21))

    def test_supported_capabilities(self):
        out = self.get('--sel', '3')
        self.assertEqual(self.only(OPC_GET_FEATURES).sel, 3)
        self.assertIn('Feature is saveable', out)
        self.assertIn('Feature is changeable', out)
        self.assertNotIn('Feature is per-namespace', out)
        self.assertNotIn('Max PCIe lanes:', out)
        self.assertNotIn('Max PCIe speed:', out)

    def test_controller_failure(self):
        self.server.features[self.controller_class.fid] = lambda cmd: Reply(
            status=SC_INVALID_FIELD)
        result = self.run_cmd(GET_CMD)
        self.assertNotEqual(result.returncode, 0)
        self.only(OPC_GET_FEATURES)
        self.assertNotIn('get-feature:0xCB', result.stdout)


class TestSetMaxPcie(OCPUUIDTests, MaxPcieTestBase):
    without_uuid = (OPC_SET_FEATURES, SET_CMD, '--lanes', '4', '--speed', '5')

    def set_ok(self, *args):
        result = self.assertOk(self.run_cmd(SET_CMD, *args))
        return result.stdout, self.only(OPC_SET_FEATURES)

    def test_all_lane_and_speed_encodings(self):
        for lane_code, lanes in enumerate((1, 2, 4, 8)):
            for speed_code, speed in enumerate(range(3, 8)):
                with self.subTest(lanes=lanes, speed=speed):
                    value = (lane_code << 4) | speed_code
                    out, cmd = self.set_ok('--lanes', str(lanes),
                                           '--speed', str(speed))
                    self.assertEqual((cmd.cdw11, cmd.cdw10 & SV, cmd.nsid,
                                      cmd.uuid_index),
                                     (value, SV, 0, UUID_INDEX))
                    self.assertIn(f'set to 0x{value:04x}', out)
                    self.assertIn('next power cycle', out)

    def test_factory_default(self):
        out, cmd = self.set_ok('--factory-default')
        self.assertEqual((cmd.cdw11, cmd.cdw10 & SV, cmd.nsid, cmd.uuid_index),
                         (FACTORY_DEFAULT, SV, 0, UUID_INDEX))
        self.assertIn('set to 0x0100', out)
        self.assertIn('next power cycle', out)

    def test_namespace_id(self):
        _, cmd = self.set_ok('--factory-default', '--namespace-id',
                             str(NSID_ALL))
        self.assertEqual(cmd.nsid, NSID_ALL)

    def test_no_uuid_skips_lookup(self):
        self.server.uuid_slot = None
        _, cmd = self.set_ok('--factory-default', '--no-uuid')
        self.assertEqual(self.server.identifies(CNS_UUID_LIST), [])
        self.assertEqual(cmd.uuid_index, 0)

    def test_invalid_options_are_refused_before_sending(self):
        cases = [(), ('--lanes', '4'), ('--speed', '5'),
                 ('--lanes', '0', '--speed', '5'),
                 ('--lanes', '3', '--speed', '5'),
                 ('--lanes', '16', '--speed', '5'),
                 ('--lanes', '4', '--speed', '2'),
                 ('--lanes', '4', '--speed', '8'),
                 ('--factory-default', '--lanes', '4'),
                 ('--factory-default', '--speed', '5'),
                 ('--factory-default', '--lanes', '0', '--speed', '0')]
        for args in cases:
            with self.subTest(args=args):
                result = self.run_cmd(SET_CMD, *args)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.cmds(OPC_SET_FEATURES), [])
                self.assertEqual(self.server.identifies(CNS_UUID_LIST), [])

    def test_controller_failure(self):
        self.server.set_status = SC_INVALID_FIELD
        result = self.run_cmd(SET_CMD, '--factory-default')
        self.assertNotEqual(result.returncode, 0)
        self.only(OPC_SET_FEATURES)
        self.assertNotIn('set to', result.stdout)


if __name__ == '__main__':
    main()