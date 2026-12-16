"""Tests for cygnet_build.pack: the packed, range-readable data files."""

import gzip
import json

import pytest

from cygnet_build.pack import (
    PackLayout,
    PackWriter,
    gzip_member,
    load_index,
    pack_get,
    read_group,
    read_pack,
)

VERSION = '20260101000000'


def write(tmp_path, records, name='things', layout=None, version=VERSION):
    writer = PackWriter(tmp_path, name, version, layout or PackLayout())
    for key, value in records:
        writer.add(key, value)
    return writer.close()


def test_gzip_member_is_plain_gzip_and_deterministic():
    data = 'kākāpō\n'.encode() * 100

    member = gzip_member(data)

    assert gzip.decompress(member) == data
    assert member == gzip_member(data)


def test_standard_gzip_reads_every_record_back(tmp_path):
    records = [(i, {'n': i, 'label': f'concept {i}'}) for i in range(1, 100)]

    descriptor = write(tmp_path, records)

    index = load_index(tmp_path, 'things', VERSION)
    assert list(read_pack(tmp_path, index)) == records
    assert descriptor['records'] == index['records'] == 99
    assert descriptor['index'] == f'things-{VERSION}.idx.json'
    assert descriptor['files'] == [f'things-{VERSION}-01.gz']
    assert descriptor['bytes'] == (tmp_path / descriptor['files'][0]).stat().st_size


def test_every_key_is_found_through_the_index(tmp_path):
    records = [(i * 3, {'n': i}) for i in range(1, 200)]
    write(tmp_path, records, layout=PackLayout(max_records=7))
    index = load_index(tmp_path, 'things', VERSION)

    found = {key: pack_get(tmp_path, index, key) for key, _ in records}

    assert found == dict(records)
    assert len(index['first']) == 29          # 199 records in groups of 7
    assert index['offsets'][0] == 0 and len(index['offsets']) == 30


def test_a_key_the_pack_does_not_have_is_none(tmp_path):
    write(tmp_path, [(10, 'a'), (20, 'b')])
    index = load_index(tmp_path, 'things', VERSION)

    assert pack_get(tmp_path, index, 5) is None       # before the first group
    assert pack_get(tmp_path, index, 15) is None      # inside a group
    assert pack_get(tmp_path, index, 99) is None      # after the last


def test_each_group_is_one_gzip_member_at_its_offset(tmp_path):
    write(tmp_path, [(i, 'x' * 50) for i in range(40)], layout=PackLayout(max_records=10))
    index = load_index(tmp_path, 'things', VERSION)
    data = (tmp_path / index['parts'][0]['file']).read_bytes()

    members = [data[a:b] for a, b in zip(index['offsets'], index['offsets'][1:])]

    assert len(members) == 4
    assert all(m[:2] == b'\x1f\x8b' for m in members)
    assert [len(gzip.decompress(m).splitlines()) for m in members] == [10, 10, 10, 10]
    assert list(read_group(tmp_path, index, 2)) == list(range(20, 30))


def test_a_group_closes_before_it_grows_past_max_raw(tmp_path):
    write(tmp_path, [(i, 'x' * 400) for i in range(10)], layout=PackLayout(max_records=100, max_raw=1000))
    index = load_index(tmp_path, 'things', VERSION)

    assert index['first'] == [0, 2, 4, 6, 8]


def test_a_record_larger_than_max_raw_gets_its_own_group(tmp_path):
    big = {'senses': 'x' * 184_000}
    write(tmp_path, [(1, 'small'), (2, big), (3, 'small')])
    index = load_index(tmp_path, 'things', VERSION)

    assert index['first'] == [1, 2, 3]
    assert pack_get(tmp_path, index, 2) == big


def test_parts_split_at_group_boundaries(tmp_path):
    import random
    rng = random.Random(3)
    records = [(i, ''.join(rng.choices('abcdefghijklmnop', k=300))) for i in range(300)]

    descriptor = write(tmp_path, records, layout=PackLayout(max_records=10, part_bytes=10_000))

    index = load_index(tmp_path, 'things', VERSION)
    assert len(index['parts']) > 2
    assert descriptor['files'] == [p['file'] for p in index['parts']]
    for part in index['parts']:
        assert part['start'] in index['offsets']
        assert (tmp_path / part['file']).stat().st_size == part['bytes'] <= 10_000
    assert sum(p['bytes'] for p in index['parts']) == index['offsets'][-1] == descriptor['bytes']
    assert list(read_pack(tmp_path, index)) == records
    assert {k: pack_get(tmp_path, index, k) for k, _ in records} == dict(records)


def test_parts_are_about_four_megabytes():
    """Where something between the page and the host ignores Range
    requests, the page reads a whole part: parts are kept small."""
    assert PackLayout().part_bytes == 4_000_000


def test_string_keys_sort_by_code_point(tmp_path):
    # U+FF21 (fullwidth A) sorts before U+1F600 by code point, but after it
    # in UTF-16 code units, which is how JavaScript compares strings.
    keys = ['a', 'b\tc', 'z', 'é', 'Ａ', '😀']
    write(tmp_path, [(k, [k]) for k in keys], layout=PackLayout(max_records=2))
    index = load_index(tmp_path, 'things', VERSION)

    assert index['keyType'] == 'str'
    assert index['first'] == ['a', 'z', 'Ａ']
    assert [pack_get(tmp_path, index, k) for k in keys] == [[k] for k in keys]


@pytest.mark.parametrize(('keys', 'error'), [
    ([2, 1], ValueError), ([1, 1], ValueError), (['b', 'a'], ValueError),
    ([1, 'a'], TypeError), ([True], TypeError), ([1.5], TypeError),
])
def test_keys_must_increase_and_keep_one_type(tmp_path, keys, error):
    writer = PackWriter(tmp_path, 'things', VERSION)

    with pytest.raises(error):
        for key in keys:
            writer.add(key, None)


def test_the_same_records_give_the_same_bytes(tmp_path):
    records = [(i, {'d': f'definition {i}'}) for i in range(500)]

    write(tmp_path / 'a', records)
    write(tmp_path / 'b', records)

    for file in sorted(p.name for p in (tmp_path / 'a').iterdir()):
        assert (tmp_path / 'a' / file).read_bytes() == (tmp_path / 'b' / file).read_bytes()


def test_files_of_an_older_build_are_removed(tmp_path):
    write(tmp_path, [(1, 'old')], version='20250101000000')
    write(tmp_path, [(1, 'other pack')], name='things2', version='20250101000000')
    (tmp_path / 'manifest.json').write_text('{}')

    write(tmp_path, [(1, 'new')])

    assert sorted(p.name for p in tmp_path.iterdir()) == [
        'manifest.json',
        f'things-{VERSION}-01.gz', f'things-{VERSION}.idx.json',
        'things2-20250101000000-01.gz', 'things2-20250101000000.idx.json',
    ]


def test_a_build_that_stops_leaves_the_finished_pack_readable(tmp_path):
    """Even one of the same version: nothing is replaced until close()."""
    write(tmp_path, [(key, f'first build {key}') for key in range(40)])
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}

    stopped = PackWriter(tmp_path, 'things', VERSION, PackLayout(max_records=4))
    for key in range(40):
        stopped.add(key, f'second build {key}')

    assert {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.name in before} == before
    index = load_index(tmp_path, 'things', VERSION)
    assert dict(read_pack(tmp_path, index)) == {key: f'first build {key}' for key in range(40)}


def test_the_files_of_a_build_that_stopped_are_removed_by_the_next(tmp_path):
    stopped = PackWriter(tmp_path, 'things', '20250101000000', PackLayout(max_records=4))
    for key in range(40):
        stopped.add(key, 'never finished')

    descriptor = write(tmp_path, [(1, 'new')])

    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([descriptor['index'], *descriptor['files']])
    assert pack_get(tmp_path, load_index(tmp_path, 'things', VERSION), 1) == 'new'


def test_an_empty_pack_has_an_index_and_no_parts(tmp_path):
    descriptor = write(tmp_path, [])

    index = load_index(tmp_path, 'things', VERSION)
    assert descriptor == {'index': f'things-{VERSION}.idx.json', 'files': [], 'bytes': 0, 'records': 0}
    assert index['first'] == [] and index['offsets'] == [0]
    assert pack_get(tmp_path, index, 1) is None
    assert json.loads((tmp_path / descriptor['index']).read_text())['format'] == 1
