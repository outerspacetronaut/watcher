#!/usr/bin/env python3
"""Offline input-boundary tests. No model, credential, network or review verdict."""
import base64
from dataclasses import FrozenInstanceError
import json
import struct
import unittest
import zlib

import codex_review_request as protocol


def png(width=1, height=1):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(b'\0\0\0\0')) + chunk(b'IEND', b''))


class Requests(unittest.TestCase):
    def setUp(self):
        self.run_id = 'a' * 32
        self.data = dict(version=1, run_id=self.run_id, request_id='b' * 32,
                         role='reviewer', commit='c' * 40,
                         context={'text': 'Review this exact committed change.'}, images=[])

    def wire(self):
        return json.dumps(self.data).encode()

    def decode(self):
        return protocol.decode_request(self.wire(), self.run_id)

    def usability(self):
        self.data.update(role='usability', context={'ask': 'Show an alert.', 'you_get': 'A visible alert.'},
                         images=[base64.b64encode(png()).decode()])

    def test_snapshot_is_immutable_and_has_no_verdict(self):
        r = self.decode()
        self.data['context']['text'] = 'changed'
        self.assertEqual(r.context, 'Review this exact committed change.')
        with self.assertRaises(FrozenInstanceError):
            r.role = 'usability'
        self.assertFalse(hasattr(r, 'verdict'))

    def test_usability_copies_screenshot_bytes(self):
        self.usability()
        r = self.decode()
        self.assertEqual(r.images, (png(),))
        self.assertEqual(r.commit, 'c' * 40)

    def test_version2_image_provenance_is_explicit_ordered_and_immutable(self):
        self.usability();self.data.update(version=2,image_roles=['after','before'])
        self.data['images']*=2
        request=self.decode();self.assertEqual(request.image_roles,('after','before'))
        self.data['image_roles'][0]='before'
        self.assertEqual(request.image_roles,('after','before'))
        self.assertEqual(len(request.images),2)

    def test_ambiguous_multiple_images_and_invalid_roles_fail_closed(self):
        self.usability();self.data['images']*=2
        with self.assertRaisesRegex(protocol.RequestError,'image-role'):self.decode()
        self.data['version']=2
        for roles in [[],['after'],['before','before'],['after','source diff'],['after',True],None,'after']:
            with self.subTest(roles=roles):
                self.data['image_roles']=roles
                with self.assertRaises(protocol.RequestError):self.decode()
        self.data['image_roles']=['after','before'];self.assertEqual(self.decode().image_roles,('after','before'))

    def test_source_review_version2_cannot_carry_image_roles(self):
        self.data.update(version=2,image_roles=[])
        self.assertEqual(self.decode().image_roles,())
        self.data['image_roles']=['after']
        with self.assertRaises(protocol.RequestError):self.decode()

    def test_authority_fields_are_rejected(self):
        for key in ['command', 'executable', 'model', 'sandbox', 'environment', 'cwd', 'context_file']:
            with self.subTest(key=key):
                self.data[key] = '/bin/sh'
                with self.assertRaises(protocol.RequestError):
                    self.decode()
                del self.data[key]

    def test_wrong_run_and_non_exact_head_rejected(self):
        self.data['run_id'] = 'd' * 32
        with self.assertRaises(protocol.RequestError):
            self.decode()
        self.data['run_id'] = self.run_id
        for sha in ['HEAD', 'main', 'c' * 7, 'C' * 40, 'c' * 40 + ';true', None]:
            self.data['commit'] = sha
            with self.assertRaises(protocol.RequestError):
                self.decode()

    def test_duplicate_json_fields_rejected_at_any_level(self):
        for wire in [self.wire().replace(b'"version": 1', b'"version": 1, "version": 1'),
                     self.wire().replace(b'"text":', b'"text":"hidden", "text":')]:
            with self.assertRaises(protocol.RequestError):
                protocol.decode_request(wire, self.run_id)

    def test_role_and_version_types_are_strict(self):
        for role in ['builder', '../reviewer', ['reviewer'], None]:
            self.data['role'] = role
            with self.assertRaises(protocol.RequestError):
                self.decode()
        self.data['role'] = 'reviewer'
        for version in [True, '1', 1.0, 3]:
            self.data['version'] = version
            with self.assertRaises(protocol.RequestError):
                self.decode()

    def test_context_encoding_and_byte_limits(self):
        for text in ['', '\0', '\ud800', '\u00e9' * (protocol.MAX_CONTEXT_BYTES // 2 + 1)]:
            self.data['context']['text'] = text
            with self.assertRaises(protocol.RequestError):
                self.decode()

    def test_usability_does_not_accept_diff_field(self):
        self.usability()
        self.data['context']['diff'] = 'source'
        with self.assertRaises(protocol.RequestError):
            self.decode()

    def test_screenshots_required_only_for_usability(self):
        self.data['images'] = [base64.b64encode(png()).decode()]
        with self.assertRaises(protocol.RequestError):
            self.decode()
        self.usability()
        self.data['images'] = []
        with self.assertRaises(protocol.RequestError):
            self.decode()

    def test_images_are_data_never_paths(self):
        self.usability()
        for value in ['/etc/passwd', {'path': '/etc/passwd'}, 'file:///tmp/x.png', base64.b64encode(b'not png').decode()]:
            self.data['images'] = [value]
            with self.assertRaises(protocol.RequestError):
                self.decode()

    def test_image_count_size_and_dimensions(self):
        self.usability()
        for images in [[self.data['images'][0]] * (protocol.MAX_IMAGES + 1),
                       ['A' * (4 * ((protocol.MAX_IMAGE_BYTES + 2) // 3) + 4)],
                       [base64.b64encode(png(8193, 1)).decode()],
                       [base64.b64encode(png(8192, 8192)).decode()],
                       [base64.b64encode(png(0, 1)).decode()]]:
            self.data['images'] = images
            with self.assertRaises(protocol.RequestError):
                self.decode()

    def test_wire_limit_and_bad_json(self):
        for wire in [b' ' * (protocol.MAX_WIRE_BYTES + 1), b'\xff', b'{} garbage', b'[1]', b'{"x":NaN}',
                     b'[' * 2000 + b']' * 2000]:
            with self.assertRaises(protocol.RequestError):
                protocol.decode_request(wire, self.run_id)

    def test_duplicate_requests_do_not_execute_twice(self):
        window = protocol.RequestWindow(self.run_id)
        window.accept(self.wire())
        with self.assertRaisesRegex(protocol.RequestError, 'duplicate'):
            window.accept(self.wire())
        self.assertEqual(window.attempts, 2)

    def test_invalid_requests_exhaust_finite_window(self):
        window = protocol.RequestWindow(self.run_id)
        for _ in range(protocol.MAX_REQUESTS):
            with self.assertRaises(protocol.RequestError):
                window.accept(b'{}')
        with self.assertRaisesRegex(protocol.RequestError, 'limit'):
            window.accept(self.wire())

    def test_retry_never_extends_deadline(self):
        clock = [10.0]
        window = protocol.RequestWindow(self.run_id, clock=lambda: clock[0])
        deadline = window.deadline
        window.accept(self.wire())
        clock[0] = deadline
        self.data['request_id'] = 'd' * 32
        with self.assertRaisesRegex(protocol.RequestError, 'expired'):
            window.accept(self.wire())
        self.assertEqual(window.deadline, deadline)

    def test_parent_identity_is_validated(self):
        for value in ['not-run-id', None, ['a' * 32]]:
            with self.assertRaises(protocol.RequestError):
                protocol.RequestWindow(value)


if __name__ == '__main__':
    unittest.main()
