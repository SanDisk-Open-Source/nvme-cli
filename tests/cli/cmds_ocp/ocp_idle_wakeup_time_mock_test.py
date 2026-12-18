#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# This file is part of nvme-cli.
# Copyright (c) 2026 Micron Technology, Inc.
#
# Authors: Broc Going <bgoing@micron.com>
"""Tests for the OCP Idle Wake Up Time Get/Set commands against a mock.

The command is checked against the OCP specification (2.7 section
4.15.22, the first version to define FID CAh): Get Features returns the
Idle Wake Up Time in milliseconds in Dword 0 bits 15:0, 0000h meaning
disabled, bits 31:16 reserved (GIDLE-1, 2). The feature may be saved
(SIDLE-10).

Tests in this module verify:
  * The command reads with the SEL and NSID given and the OCP UUID index
    (UUID-3), or index 0 with --no-uuid.
  * A time of 0 is shown as disabled, any other as the time Dword 0
    reports, and SEL 3 as capabilities.
  * Without the OCP UUID nothing is read, and the command fails.
    * Set Features encodes milliseconds in CDW11 bits 15:0, optionally sets
        SV, accepts 0 to disable and the full 16-bit range, and handles UUIDs
        and controller errors.

Runs nowhere but Linux: libmock_nvme.so is an LD_PRELOAD shim.

Usage: python3 ocp_idle_wakeup_time_mock_test.py <nvme-binary> <mock-lib>
"""
import re
import unittest

from tests.cli.nvme_mock import (CNS_UUID_LIST, NSID_ALL, OPC_GET_FEATURES,
                                 OPC_SET_FEATURES, SC_INVALID_FIELD, main)
from tests.cli.cmds_ocp.ocp_mock_test import (SEL_NAMES, UUID_INDEX,
                                         OCPFeatureController,
                                         OCPFeatureTestBase, OCPUUIDTests)

RESERVED_BIT = 1 << 16

COMMAND = 'get-idle-wakeup-time'
SET_COMMAND = 'set-idle-wakeup-time'
VALUE_RE = re.compile(
    r'get-feature:CAh[ ,]SEL=(\w+),IWUT (Disabled|is): ((?:0x)?[0-9a-f]+)')


class IdleWakeupTimeController(OCPFeatureController):

    fid = 0xCA

    def __init__(self, sock_path):
        super().__init__(sock_path)
        # Current 250 ms; the factory default is the shortest the device
        # supports (GIDLE-2); saved disabled.
        self.dword0.update({0: 250, 1: 100, 2: 0})


class TestGetIdleWakeupTime(OCPUUIDTests, OCPFeatureTestBase):

    controller_class = IdleWakeupTimeController
    without_uuid = (OPC_GET_FEATURES, COMMAND)

    def got(self, *args):
        """Run get-idle-wakeup-time; returns the (SEL name, state, value)
        printed and the Get Features sent."""
        result = self.assertOk(self.run_cmd(COMMAND, *args))
        match = VALUE_RE.search(result.stdout)
        self.assertIsNotNone(match, result.stdout)
        return ((match.group(1), match.group(2), int(match.group(3), 16)),
                self.only(OPC_GET_FEATURES))

    def test_sel(self):
        for sel, name in enumerate(SEL_NAMES[:3]):
            value = self.server.dword0[sel]
            with self.subTest(sel=sel):
                printed, cmd = self.got('--sel', str(sel))
                self.assertEqual(cmd.sel, sel)
                self.assertEqual(
                    printed, (name, 'is' if value else 'Disabled', value))

    def test_largest_time(self):
        self.server.dword0[0] = 0xFFFF
        printed, _ = self.got()
        self.assertEqual(printed, ('Current', 'is', 0xFFFF))

    def test_read_with_nsid_0_and_the_ocp_uuid_index(self):
        _, cmd = self.got()
        self.assertEqual((cmd.sel, cmd.nsid, cmd.uuid_index),
                         (0, 0, UUID_INDEX))

    def test_namespace_id(self):
        _, cmd = self.got('--namespace-id', str(NSID_ALL))
        self.assertEqual(cmd.nsid, NSID_ALL)

    def test_no_uuid_reads_index_0(self):
        _, cmd = self.got('--no-uuid')
        self.assertEqual(cmd.uuid_index, 0)

    def test_sel_3_prints_the_capabilities(self):
        result = self.assertOk(self.run_cmd(COMMAND, '--sel', '3'))
        self.assertIn('Feature is saveable', result.stdout)
        self.assertIn('Feature is changeable', result.stdout)
        self.assertNotIn('Feature is per-namespace', result.stdout)
        self.assertNotIn('IWUT', result.stdout)
        self.assertEqual(self.only(OPC_GET_FEATURES).sel, 3)

    def test_time_is_dword_0_bits_15_0(self):
        """Reserved bits do not affect the time or disabled state."""
        self.server.dword0[0] = RESERVED_BIT
        printed, _ = self.got()
        self.assertEqual(printed, ('Current', 'Disabled', 0))

    def test_reserved_bits_are_not_shown_as_time(self):
        self.server.dword0[0] = RESERVED_BIT | 250
        printed, _ = self.got()
        self.assertEqual(printed, ('Current', 'is', 250))


class TestSetIdleWakeupTime(OCPUUIDTests, OCPFeatureTestBase):

    controller_class = IdleWakeupTimeController
    without_uuid = (OPC_SET_FEATURES, SET_COMMAND,
                    '--idle-wakeup-time', '250')

    def set_time(self, *args):
        result = self.assertOk(self.run_cmd(SET_COMMAND, *args))
        return result.stdout, self.only(OPC_SET_FEATURES)

    def test_idle_wakeup_time_is_cdw11(self):
        for value in (0, 1, 250, 0xFFFF):
            with self.subTest(value=value):
                out, cmd = self.set_time('--idle-wakeup-time', str(value))
                self.assertEqual((cmd.fid, cmd.cdw11, cmd.cdw10 & (1 << 31),
                                  cmd.nsid, cmd.uuid_index),
                                 (0xCA, value, 0, 0, UUID_INDEX))
                if value:
                    self.assertIn(f'Idle Wake Up Time set to {value} ms', out)
                else:
                    self.assertIn('Idle Wake Up Time disabled', out)

    def test_save(self):
        out, cmd = self.set_time('--idle-wakeup-time', '250', '--save')
        self.assertEqual(cmd.cdw10 & (1 << 31), 1 << 31)
        self.assertIn('Save bit Value: 1', out)

    def test_no_uuid_skips_lookup(self):
        self.server.uuid_slot = None
        _, cmd = self.set_time('--idle-wakeup-time', '250', '--no-uuid')
        self.assertEqual(self.server.identifies(CNS_UUID_LIST), [])
        self.assertEqual(cmd.uuid_index, 0)

    def test_missing_or_out_of_range_time_is_refused(self):
        for args in ((), ('--idle-wakeup-time', '65536')):
            with self.subTest(args=args):
                result = self.run_cmd(SET_COMMAND, *args)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.cmds(OPC_SET_FEATURES), [])

    def test_controller_failure_is_reported(self):
        self.server.set_status = SC_INVALID_FIELD
        result = self.run_cmd(SET_COMMAND, '--idle-wakeup-time', '250')
        self.assertNotEqual(result.returncode, 0)
        self.only(OPC_SET_FEATURES)
        self.assertNotIn('Idle Wake Up Time set to', result.stdout)


if __name__ == '__main__':
    main()
