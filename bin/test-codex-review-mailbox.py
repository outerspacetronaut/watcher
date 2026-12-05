#!/usr/bin/env python3
"""Actual private filesystem exchange; no model/network/runtime startup claims."""
import json
import os
from pathlib import Path
import tempfile
import unittest

import codex_review_mailbox as mailbox
import codex_review_request as protocol


class Mailboxes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.run_id = 'a' * 32
        self.ident = 'b' * 32
        self.data = dict(version=1, run_id=self.run_id, request_id=self.ident,
                         role='reviewer', commit='c' * 40, context={'text': 'Read-only review.'}, images=[])
        self.wire = json.dumps(self.data).encode()
        self.request = protocol.decode_request(self.wire, self.run_id)
        self.parent = mailbox.ReviewMailbox(self.root, self.run_id)
        self.client = mailbox.ReviewMailbox(self.root, self.run_id)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.parent.close)
        self.addCleanup(self.client.close)

    def body(self, suffix='.request'):
        return self.root / (self.ident + suffix) / 'body'

    def test_request_snapshot_and_reply_roundtrip(self):
        self.client.publish_request(self.ident, self.wire)
        ident, wire = self.parent.receive()
        request = protocol.RequestWindow(self.run_id).accept(wire)
        self.assertEqual(ident, request.request_id)
        self.parent.publish_reply(request, b'opaque runtime result; not a verdict from transport')
        self.assertEqual(self.client.read_reply(request), b'opaque runtime result; not a verdict from transport')
        self.assertIsNone(self.parent.receive())

    def test_input_and_output_permissions_are_private(self):
        self.client.publish_request(self.ident, self.wire)
        self.parent.publish_reply(self.request, b'result')
        for suffix in ['.request', '.reply']:
            directory = self.root / (self.ident + suffix)
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            for name in ['body', 'ready']:
                self.assertEqual((directory / name).stat().st_mode & 0o777, 0o600)

    def test_unready_partial_request_is_not_consumed(self):
        directory = self.root / (self.ident + '.request')
        directory.mkdir(mode=0o700)
        body = directory / 'body'
        body.write_bytes(b'{"partial":')
        body.chmod(0o600)
        self.assertIsNone(self.parent.receive())
        body.write_bytes(self.wire)
        ready = directory / 'ready'
        ready.touch(mode=0o600)
        self.assertEqual(self.parent.receive(), (self.ident, self.wire))

    def test_publish_never_replaces_existing_request_or_reply(self):
        self.client.publish_request(self.ident, self.wire)
        with self.assertRaises(FileExistsError):
            self.client.publish_request(self.ident, b'changed')
        self.assertEqual(self.body().read_bytes(), self.wire)
        self.parent.publish_reply(self.request, b'original')
        with self.assertRaises(FileExistsError):
            self.parent.publish_reply(self.request, b'changed')
        self.assertEqual(self.client.read_reply(self.request), b'original')

    def test_root_symlink_and_nonprivate_permissions_rejected(self):
        alias = self.root / 'alias'
        alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(OSError):
            mailbox.ReviewMailbox(alias, self.run_id)
        self.root.chmod(0o755)
        with self.assertRaises(mailbox.MailboxError):
            mailbox.ReviewMailbox(self.root, self.run_id)
        self.root.chmod(0o700)

    def test_symlinked_entry_rejected_without_following(self):
        (self.root / (self.ident + '.request')).symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(OSError):
            self.parent.receive()
        self.assertIsNone(self.parent.receive())

    def test_symlinked_body_and_hardlinks_are_rejected(self):
        self.client.publish_request(self.ident, self.wire)
        outside = self.root / 'unrelated'
        outside.write_bytes(b'not a request')
        outside.chmod(0o600)
        self.body().unlink()
        self.body().symlink_to(outside)
        with self.assertRaises(OSError):
            self.parent.receive()
        self.body().unlink()
        os.link(outside, self.body())
        with self.assertRaises(mailbox.MailboxError):
            mailbox._read(self.client.fd, 'unrelated', 100)

    def test_fifo_body_rejected_without_blocking(self):
        self.client.publish_request(self.ident, self.wire)
        self.body().unlink()
        os.mkfifo(self.body(), 0o600)
        with self.assertRaises(mailbox.MailboxError):
            self.parent.receive()

    def test_oversized_sparse_body_rejected_before_read(self):
        self.client.publish_request(self.ident, self.wire)
        with self.body().open('wb') as stream:
            stream.truncate(protocol.MAX_WIRE_BYTES + 1)
        with self.assertRaisesRegex(mailbox.MailboxError, 'pre-read'):
            self.parent.receive()

    def test_ready_must_be_private_regular_empty_file(self):
        self.client.publish_request(self.ident, self.wire)
        ready = self.body().with_name('ready')
        ready.write_bytes(b'not empty')
        with self.assertRaises(mailbox.MailboxError):
            self.parent.receive()

    def test_entry_limit_is_bounded_even_for_unknown_names(self):
        for i in range(mailbox.MAX_ENTRIES + 1):
            (self.root / ('unexpected-%s' % i)).touch()
        with self.assertRaises(mailbox.MailboxError):
            self.parent.receive()
        with self.assertRaises(mailbox.MailboxError):
            self.client.publish_request(self.ident, self.wire)

    def test_identity_cannot_escape_mailbox(self):
        for value in ['../escape', '/tmp/escape', 'b' * 33, None]:
            with self.assertRaises(mailbox.MailboxError):
                self.client.publish_request(value, self.wire)

    def test_reply_bound_and_binding_to_run_role_commit_request(self):
        with self.assertRaises(mailbox.MailboxError):
            self.parent.publish_reply(self.request, b'x' * (mailbox.MAX_REPLY_BYTES + 1))
        self.parent.publish_reply(self.request, b'genuine output must come from supervisor')
        body = self.body('.reply')
        data = json.loads(body.read_bytes())
        for field, value in [('run_id', 'd' * 32), ('request_id', 'd' * 32),
                             ('role', 'usability'), ('commit', 'd' * 40), ('version', True)]:
            changed = dict(data, **{field: value})
            body.write_text(json.dumps(changed))
            with self.assertRaises(mailbox.MailboxError):
                self.client.read_reply(self.request)

    def test_reply_duplicate_fields_and_invalid_payload_rejected(self):
        self.parent.publish_reply(self.request, b'output')
        original = self.body('.reply').read_bytes()
        for wire in [original.replace(b'"version": 1', b'"version": 1, "version": 1'),
                     b'[]', original.replace(b'b3V0cHV0', b'////???')]:
            self.body('.reply').write_bytes(wire)
            with self.assertRaises(mailbox.MailboxError):
                self.client.read_reply(self.request)

    def test_root_descriptor_is_pinned_and_close_is_idempotent(self):
        moved = self.root.with_name(self.root.name + '-moved')
        self.root.rename(moved)
        self.addCleanup(lambda: moved.rename(self.root))
        self.client.publish_request(self.ident, self.wire)
        self.assertEqual(self.parent.receive(), (self.ident, self.wire))
        self.parent.close()
        self.parent.close()
        with self.assertRaises(mailbox.MailboxError):
            self.parent.receive()

    def test_transport_does_not_validate_or_execute_request(self):
        # Deliberately malformed bytes can cross transport. The parent's protocol
        # validator must reject them; the mailbox cannot fabricate a model result.
        self.client.publish_request(self.ident, b'not JSON')
        ident, wire = self.parent.receive()
        with self.assertRaises(protocol.RequestError):
            protocol.RequestWindow(self.run_id).accept(wire)
        self.assertEqual(ident, self.ident)
        self.assertFalse((self.root / (self.ident + '.reply')).exists())

    def test_parent_intake_binds_protocol_window_and_filename(self):
        window = protocol.RequestWindow(self.run_id)
        self.client.publish_request('d' * 32, self.wire)
        with self.assertRaisesRegex(mailbox.MailboxError, 'filename identity'):
            self.parent.receive_request(window)
        self.assertEqual(window.attempts, 1)
        with self.assertRaises(mailbox.MailboxError):
            self.parent.receive_request(protocol.RequestWindow('e' * 32))
        self.assertFalse((self.root / (self.ident + '.reply')).exists())

    def test_validated_intake_cannot_replay_even_with_new_receiver(self):
        window = protocol.RequestWindow(self.run_id)
        self.client.publish_request(self.ident, self.wire)
        self.assertEqual(self.parent.receive_request(window), self.request)
        with mailbox.ReviewMailbox(self.root, self.run_id) as replacement:
            with self.assertRaisesRegex(protocol.RequestError, 'duplicate'):
                replacement.receive_request(window)

    def test_closed_mailbox_cannot_read_reply_relative_to_cwd(self):
        self.parent.close()
        with self.assertRaisesRegex(mailbox.MailboxError, 'closed'):
            self.parent.read_reply(self.request)


if __name__ == '__main__':
    unittest.main()
