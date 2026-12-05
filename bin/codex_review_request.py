"""Untrusted request validation for a future parent-side Codex review runner.

This module never starts a process, reads a caller path, or returns a verdict.
The adapter does not yet use it. Transport, runtime supervision and exact-head
checks against Git must be implemented and qualified before enabling the bridge.
"""
import base64
import binascii
from dataclasses import dataclass
import json
import re
import struct
import time


MAX_WIRE_BYTES = 12 * 1024 * 1024
MAX_CONTEXT_BYTES = 64 * 1024
MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_IMAGES = 4
MAX_REQUESTS = 8
MAX_SESSION_SECONDS = 1800


class RequestError(ValueError):
    pass


@dataclass(frozen=True)
class ReviewRequest:
    run_id: str
    request_id: str
    role: str
    commit: str
    context: str
    images: tuple
    image_roles: tuple = ()


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise RequestError('duplicate JSON field')
        result[key] = value
    return result


def _fields(value, fields):
    if type(value) is not dict or set(value) != set(fields):
        raise RequestError('unexpected request fields')


def _text(value):
    if type(value) is not str or not value.strip() or '\0' in value:
        raise RequestError('invalid review context')
    try:
        if len(value.encode('utf-8')) > MAX_CONTEXT_BYTES:
            raise RequestError('review context too large')
    except UnicodeError as exc:
        raise RequestError('invalid context encoding') from exc
    return value


def _png(encoded):
    if type(encoded) is not str or len(encoded) > 4 * ((MAX_IMAGE_BYTES + 2) // 3):
        raise RequestError('image too large or invalid')
    try:
        image = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise RequestError('invalid image encoding') from exc
    # These are bounded input/snapshot checks, not a complete PNG decoder. The
    # eventual runtime must still fail closed if an image cannot be decoded.
    if (len(image) > MAX_IMAGE_BYTES or len(image) < 33 or
            image[:8] != b'\x89PNG\r\n\x1a\n' or
            image[8:16] != b'\x00\x00\x00\rIHDR'):
        raise RequestError('expected bounded PNG screenshot')
    width, height = struct.unpack('>II', image[16:24])
    if not (0 < width <= 8192 and 0 < height <= 8192 and width * height <= 16777216):
        raise RequestError('image dimensions exceed limit')
    return image


def screenshot_roles(count, roles):
    """Fixed provenance labels only; never free text, a verdict or authority."""
    if type(count) is not int or not 0 < count <= MAX_IMAGES or type(roles) not in (list, tuple):
        raise RequestError('invalid screenshot role count')
    if not roles and count == 1:
        return ('after',)  # Unambiguous legacy single proposed image.
    if (len(roles) != count or any(type(x) is not str or x not in ('after', 'before') for x in roles)
            or 'after' not in roles):
        raise RequestError('each screenshot needs --image-role after or before; at least one after is required')
    return tuple(roles)


def decode_request(wire, expected_run_id):
    """Decode an already bounded byte snapshot; no filesystem or shell authority.

    The future transport must enforce MAX_WIRE_BYTES *before* allocation/read,
    reject symlinks/FIFOs and snapshot regular input. This check is defense in depth.
    A commit string is identity data, not proof of checkout freshness or a review.
    """
    if type(expected_run_id) is not str or not re.fullmatch('[0-9a-f]{32}', expected_run_id):
        raise RequestError('invalid parent run identity')
    if type(wire) is not bytes or len(wire) > MAX_WIRE_BYTES:
        raise RequestError('request exceeds wire limit')
    try:
        data = json.loads(wire.decode('utf-8'), object_pairs_hook=_object,
                          parse_constant=lambda _: (_ for _ in ()).throw(RequestError('invalid JSON constant')))
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise RequestError('invalid review request JSON') from exc
    if type(data) is not dict or type(data.get('version')) is not int or data['version'] not in (1,2):
        raise RequestError('unsupported protocol version')
    fields=('version', 'run_id', 'request_id', 'role', 'commit', 'context', 'images')
    _fields(data,fields + (('image_roles',) if data['version']==2 else ()))
    if data['run_id'] != expected_run_id:
        raise RequestError('request belongs to another run')
    if type(data['request_id']) is not str or not re.fullmatch('[0-9a-f]{32}', data['request_id']):
        raise RequestError('invalid request identity')
    if type(data['commit']) is not str or not re.fullmatch('[0-9a-f]{40}', data['commit']):
        raise RequestError('expected exact commit SHA')
    if type(data['role']) is not str or data['role'] not in ('reviewer', 'usability'):
        raise RequestError('unsupported review role')
    images = data['images']
    if type(images) is not list or len(images) > MAX_IMAGES:
        raise RequestError('invalid screenshot count')
    labels=data.get('image_roles',[])
    if type(labels) is not list:raise RequestError('invalid screenshot roles')
    if data['role'] == 'reviewer':
        _fields(data['context'], ('text',))
        context = _text(data['context']['text'])
        if images or labels:
            raise RequestError('source reviewer does not accept screenshots or screenshot roles')
        labels=()
    else:
        # A usability request cannot carry a diff, test log or source-code field.
        # Free text can still lie; structural filtering is not semantic isolation.
        _fields(data['context'], ('ask', 'you_get'))
        context = json.dumps({k: _text(v) for k, v in data['context'].items()}, ensure_ascii=False)
        _text(context)
        if not images:
            raise RequestError('usability requires screenshots')
        labels=screenshot_roles(len(images),labels)
    return ReviewRequest(data['run_id'], data['request_id'], data['role'],
                         data['commit'], context, tuple(_png(p) for p in images),tuple(labels))


class RequestWindow:
    """One parent-owned session's finite request/replay window; not a lock.

    Use only from the single owner thread. Rejected attempts consume capacity,
    preventing an unlimited stream of invalid requests. No retry extends deadline.
    """
    def __init__(self, run_id, clock=time.monotonic):
        if type(run_id) is not str or not re.fullmatch('[0-9a-f]{32}', run_id):
            raise RequestError('invalid parent run identity')
        self.run_id = run_id
        self.clock = clock
        self.deadline = clock() + MAX_SESSION_SECONDS
        self.attempts = 0
        self.seen = set()

    def accept(self, wire):
        if self.clock() >= self.deadline:
            raise RequestError('review request window expired')
        if self.attempts >= MAX_REQUESTS:
            raise RequestError('review request limit reached')
        self.attempts += 1
        request = decode_request(wire, self.run_id)
        if request.request_id in self.seen:
            raise RequestError('duplicate review request')
        self.seen.add(request.request_id)
        return request
