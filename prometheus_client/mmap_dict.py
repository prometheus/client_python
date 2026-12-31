import json
import math
import mmap
import os
import struct
from typing import List

_INITIAL_MMAP_SIZE = 1 << 16
_pack_integer_func = struct.Struct(b'i').pack
_pack_two_doubles_func = struct.Struct(b'dd').pack
_unpack_integer = struct.Struct(b'i').unpack_from
_unpack_two_doubles = struct.Struct(b'dd').unpack_from


# struct.pack_into has atomicity issues because it will temporarily write 0 into
# the mmap, resulting in false reads to 0 when experiencing a lot of writes.
# Using direct assignment solves this issue.


def _pack_two_doubles(data, pos, value, timestamp):
    data[pos:pos + 16] = _pack_two_doubles_func(value, timestamp)


def _pack_integer(data, pos, value):
    data[pos:pos + 4] = _pack_integer_func(value)


def _read_all_values(data, used=0):
    """Yield (key, value, timestamp, pos). No locking is performed."""

    if used <= 0:
        # If not valid `used` value is passed in, read it from the file.
        used = _unpack_integer(data, 0)[0]

    pos = 8

    while pos < used:
        encoded_len = _unpack_integer(data, pos)[0]
        # check we are not reading beyond bounds
        if encoded_len + pos > used:
            raise RuntimeError('Read beyond file size detected, file is corrupted.')
        pos += 4
        encoded_key = data[pos:pos + encoded_len]
        padded_len = encoded_len + (8 - (encoded_len + 4) % 8)
        pos += padded_len
        value, timestamp = _unpack_two_doubles(data, pos)
        yield encoded_key.decode('utf-8'), value, timestamp, pos
        pos += 16


class MmapedDict:
    """A dict of doubles, backed by an mmapped file.

    The file starts with a 4 byte int, indicating how much of it is used.
    Then 4 bytes of padding.
    There's then a number of entries, consisting of a 4 byte int which is the
    size of the next field, a utf-8 encoded string key, padding to a 8 byte
    alignment, and then a 8 byte float which is the value and a 8 byte float
    which is a UNIX timestamp in seconds.

    Not thread safe.
    """

    def __init__(self, filename, read_mode=False):
        self._f = open(filename, 'rb' if read_mode else 'a+b')
        self._fname = filename
        capacity = os.fstat(self._f.fileno()).st_size
        if capacity == 0:
            self._f.truncate(_INITIAL_MMAP_SIZE)
            capacity = _INITIAL_MMAP_SIZE
        self._capacity = capacity
        self._m = mmap.mmap(self._f.fileno(), self._capacity,
                            access=mmap.ACCESS_READ if read_mode else mmap.ACCESS_WRITE)

        self._positions = {}
        self._used = _unpack_integer(self._m, 0)[0]
        if self._used == 0:
            self._used = 8
            _pack_integer(self._m, 0, self._used)
        else:
            if not read_mode:
                for key, _, _, pos in self._read_all_values():
                    self._positions[key] = pos

    @staticmethod
    def read_all_values_from_file(filename):
        with open(filename, 'rb') as infp:
            # Read the first block of data, including the first 4 bytes which tell us
            # how much of the file (which is preallocated to _INITIAL_MMAP_SIZE bytes) is occupied.
            data = infp.read(mmap.PAGESIZE)
            if not data:
                # __init__ creates the file and only truncates it to
                # _INITIAL_MMAP_SIZE afterwards, so a reader can observe it while
                # it is still empty; a process dying in that window can also leave
                # an empty file behind for good. Treat it as a file with nothing
                # recorded in it yet, mirroring the `capacity == 0` case in
                # __init__, rather than failing to unpack a header that isn't
                # there. Anything longer than this is left to fail loudly.
                return iter(())
            used = _unpack_integer(data, 0)[0]
            if used > len(data):  # Then read in the rest, if needed.
                data += infp.read(used - len(data))
        return _read_all_values(data, used)

    def _init_value(self, key):
        """Initialize a value. Lock must be held by caller."""
        encoded = key.encode('utf-8')
        # Pad to be 8-byte aligned.
        padded = encoded + (b' ' * (8 - (len(encoded) + 4) % 8))
        value = struct.pack(f'i{len(padded)}sdd'.encode(), len(encoded), padded, 0.0, 0.0)
        while self._used + len(value) > self._capacity:
            self._capacity *= 2
            self._f.truncate(self._capacity)
            self._m = mmap.mmap(self._f.fileno(), self._capacity)
        self._m[self._used:self._used + len(value)] = value

        # Update how much space we've used.
        self._used += len(value)
        _pack_integer(self._m, 0, self._used)
        self._positions[key] = self._used - 16

    def _read_all_values(self):
        """Yield (key, value, pos). No locking is performed."""
        return _read_all_values(data=self._m, used=self._used)

    def read_all_values(self):
        """Yield (key, value, timestamp). No locking is performed."""
        for k, v, ts, _ in self._read_all_values():
            yield k, v, ts

    def read_value(self, key):
        if key not in self._positions:
            self._init_value(key)
        pos = self._positions[key]
        return _unpack_two_doubles(self._m, pos)

    def write_value(self, key, value, timestamp):
        if key not in self._positions:
            self._init_value(key)
        pos = self._positions[key]
        _pack_two_doubles(self._m, pos, value, timestamp)

    def close(self):
        if self._f:
            self._m.close()
            self._m = None
            self._f.close()
            self._f = None


# Exemplar labels are limited to 128 characters in total. A character takes at
# most 4 bytes in UTF-8 and 6 bytes once a control character is escaped in
# JSON, so this leaves room for the quoting and separators as well.
_EXEMPLAR_LABELS_SIZE = 1200
_pack_exemplar_header = struct.Struct(b'qddi4x').pack
_unpack_exemplar_header = struct.Struct(b'qddi4x').unpack_from
_EXEMPLAR_HEADER_SIZE = struct.calcsize(b'qddi4x')
_ENTRY_TAIL_SIZE = _EXEMPLAR_HEADER_SIZE + _EXEMPLAR_LABELS_SIZE
_pack_long = struct.Struct(b'q').pack


def _read_all_exemplars(data, used=0):
    """Yield (key, labels, value, timestamp, pos). No locking is performed.

    Entries that are being written while they are read are skipped.
    """

    if used <= 0:
        used = _unpack_integer(data, 0)[0]

    pos = 8
    while pos < used:
        encoded_len = _unpack_integer(data, pos)[0]
        if encoded_len + pos > used:
            raise RuntimeError('Read beyond file size detected, file is corrupted.')
        pos += 4
        encoded_key = data[pos:pos + encoded_len]
        pos += encoded_len + (8 - (encoded_len + 4) % 8)
        if pos + _ENTRY_TAIL_SIZE > used:
            raise RuntimeError('Read beyond file size detected, file is corrupted.')
        seq, value, timestamp, labels_len = _unpack_exemplar_header(data, pos)
        labels_data = data[pos + _EXEMPLAR_HEADER_SIZE:pos + _EXEMPLAR_HEADER_SIZE + labels_len]
        seq_after = _unpack_exemplar_header(data, pos)[0]
        entry_pos = pos
        pos += _ENTRY_TAIL_SIZE
        # An odd or changed sequence number means a writer was in the middle
        # of an update, and an entry that was never written has none at all.
        if seq <= 0 or seq % 2 or seq != seq_after or labels_len > _EXEMPLAR_LABELS_SIZE:
            continue
        labels = json.loads(labels_data.decode('utf-8'))
        yield encoded_key.decode('utf-8'), labels, value, (None if math.isnan(timestamp) else timestamp), entry_pos


class MmapedExemplarDict:
    """A dict of exemplars, backed by an mmapped file.

    The layout follows MmapedDict, with the 8 byte header and the padded utf-8
    key in front of every entry. The entries differ in what comes after the
    key: an 8 byte sequence number, the exemplar value and timestamp as two
    doubles, the byte length of the labels, and a fixed size area holding the
    exemplar labels as JSON. Exemplars are replaced as a whole, and every key
    is given a slot only once, so the file does not grow with the number of
    exemplars written.

    The sequence number is odd while an entry is being rewritten, which lets a
    reader in another process skip an entry it might see half written.

    Not thread safe.
    """

    def __init__(self, filename):
        self._f = open(filename, 'a+b')
        self._fname = filename
        capacity = os.fstat(self._f.fileno()).st_size
        if capacity == 0:
            self._f.truncate(_INITIAL_MMAP_SIZE)
            capacity = _INITIAL_MMAP_SIZE
        self._capacity = capacity
        self._m = mmap.mmap(self._f.fileno(), self._capacity, access=mmap.ACCESS_WRITE)

        self._positions = {}
        self._used = _unpack_integer(self._m, 0)[0]
        if self._used == 0:
            self._used = 8
            _pack_integer(self._m, 0, self._used)
        else:
            for key, _, _, _, pos in _read_all_exemplars(self._m, self._used):
                self._positions[key] = pos

    @staticmethod
    def read_all_exemplars_from_file(filename):
        with open(filename, 'rb') as infp:
            data = infp.read(mmap.PAGESIZE)
            if not data:
                return iter(())
            used = _unpack_integer(data, 0)[0]
            if used > len(data):
                data += infp.read(used - len(data))
        return ((k, labels, v, ts) for k, labels, v, ts, _ in _read_all_exemplars(data, used))

    def _init_entry(self, key):
        """Reserve the slot of a key. Lock must be held by caller."""
        encoded = key.encode('utf-8')
        padded = encoded + (b' ' * (8 - (len(encoded) + 4) % 8))
        entry = struct.pack(f'i{len(padded)}s'.encode(), len(encoded), padded) + bytes(_ENTRY_TAIL_SIZE)
        while self._used + len(entry) > self._capacity:
            self._capacity *= 2
            self._f.truncate(self._capacity)
            self._m = mmap.mmap(self._f.fileno(), self._capacity)
        self._m[self._used:self._used + len(entry)] = entry
        self._used += len(entry)
        _pack_integer(self._m, 0, self._used)
        self._positions[key] = self._used - _ENTRY_TAIL_SIZE

    def write_exemplar(self, key, labels, value, timestamp):
        encoded_labels = json.dumps(labels, ensure_ascii=False).encode('utf-8')
        if len(encoded_labels) > _EXEMPLAR_LABELS_SIZE:
            raise ValueError('Exemplar labels are too large to be stored')
        if key not in self._positions:
            self._init_entry(key)
        pos = self._positions[key]
        seq = _unpack_exemplar_header(self._m, pos)[0]
        if seq % 2:
            seq += 1
        # Mark the entry as being written, fill it in, then publish it.
        self._m[pos:pos + 8] = _pack_long(seq + 1)
        header = _pack_exemplar_header(
            seq + 1, value, math.nan if timestamp is None else timestamp, len(encoded_labels))
        self._m[pos + 8:pos + _EXEMPLAR_HEADER_SIZE] = header[8:]
        start = pos + _EXEMPLAR_HEADER_SIZE
        self._m[start:start + len(encoded_labels)] = encoded_labels
        self._m[pos:pos + 8] = _pack_long(seq + 2)

    def close(self):
        if self._f:
            self._m.close()
            self._m = None
            self._f.close()
            self._f = None


def mmap_key(metric_name: str, name: str, labelnames: List[str], labelvalues: List[str], help_text: str) -> str:
    """Format a key for use in the mmap file."""
    # ensure labels are in consistent order for identity
    labels = dict(zip(labelnames, labelvalues))
    return json.dumps([metric_name, name, labels, help_text], sort_keys=True)
