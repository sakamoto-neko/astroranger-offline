#!/usr/bin/env python3
"""List AstroRanger's song table and add the songs the game leaves out.

    python astro_songs.py list [--game DIR] [--all]
    python astro_songs.py add  [--game DIR] [--no-cut] [--no-sv] [--keep-badges]
                               [--out FILE]

The game folder is --game, or the current folder or one of its parents.

`add` edits Datas/Table/ARDB.gin (a copy of the original is kept as
ARDB.gin.bak_songs the first time). With --out it writes to FILE instead. It:

  * adds the 5 cut songs that have music and Easy/Normal/Hard charts in the game
    files but no song-table entry (01_049_uzzuda, 01_055_peace,
    01_057_nangmancat, 01_074_fineday, 05_005_dde)              (--no-cut skips)
  * copies the 24 Secret Room-only "sv_" charts into the normal song list as
    "<title> [SV]". The Secret Room copies stay as they are.     (--no-sv skips)
  * removes the NEW / HOT badges from every song               (--keep-badges)

Run it after text/astro_text.py apply --install: that tool rebuilds ARDB.gin
from the Korean original and would drop the added songs.

Song table layout (ARDB.gin)
----------------------------
ARDB.gin is a dump of fixed-size arrays. The song table starts at 0x4AC24 and
has room for 500 entries of 0x86C bytes; the number of used entries is the
u32 at 0x1BAEB0. Entry layout:

  +0x00 u32 song id         +0x04 u32 "skip in Random pick"
  +0x08 u32 badge (1 NEW, 2 HOT)                      +0x0C u32 always 1
  +0x10 u32 chart id        +0x14 u32 difficulty (1 EZ, 2 NM, 3 HD)
  +0x18 u32 level           +0x1C u32 length in seconds
  +0x20 u32 BPM             +0x24 u32 genre (1 K-pop, 4 anime, 5 original, 6 UCC)
  +0x28 u32 note count      +0x2C u32 max score
  +0x30 u32[4] number of dance animations in each of the 4 groups below
  +0x40 title[260]  +0x144 artist[260]  +0x248 ogg[260]  +0x34C nod[260]
  +0x450 4 groups x 4 animation names [64] ("NONE" = empty)
  +0x850 u32 Secret Room only   +0x854/+0x858 u32 Secret Room value range
"""
import argparse, os, shutil, struct, sys, zlib

TABLE, REC, CAP, COUNT = 0x4AC24, 0x86C, 500, 0x1BAEB0
DIFF = {1: "EZ", 2: "NM", 3: "HD"}

# The 5 cut songs. uzzuda and dde use the same music as their [UCC] versions
# (06_001 / 06_002) but have their own official charts. The other three have no
# title or artist anywhere in the game files; the titles come from the file
# names and can be edited here before running `add`. Levels are estimated from
# the note count, except for uzzuda and dde, which take the levels of their
# near-identical [UCC] charts.
CUT_SONGS = [
    # file stem,          title,                       artist,                       genre, dance copied from
    ("01_049_uzzuda",     "Eojjeoda Majuchin Geudae",  "★Tinker No.5",           1, "06_001_uzzuda"),
    ("01_055_peace",      "Peace",                     "Unknown",                          1, "01_058_obbazal"),
    ("01_057_nangmancat", "Romantic Cat",              "Unknown",                          1, "01_056_hawaii"),
    ("01_074_fineday",    "Fine Day",                  "Unknown",                          1, "01_053_paris"),
    ("05_005_dde",        "Tell me",                   "Under Girls (feat. Dduk-5)",  5, "06_002_dde"),
]

# Dance animations for sv_ charts whose music isn't used by any normal song.
SV_DANCE = {
    "sv_005_garina": "01_061_garina", "sv_016_ldz2full": "05_004_LDZ2",
    "sv_017_witch": "05_013_witchdoctor", "sv_018_extra": "05_013_witchdoctor",
    "sv_020_wiexdocva": "05_013_witchdoctor", "sv_021_suzumiyaed": "04_002_Suzumi",
    "sv_023_epik": "01_050_fly", "sv_024_rewrite": "04_015_rewrite",
}

FIRST_NEW_SONG, FIRST_NEW_CHART = 500000201, 601


def find_game(path=None):
    """Locate the AstroRanger game folder (walks up from PATH or the current folder)."""
    start = os.path.abspath(path or os.getcwd())
    if os.path.isfile(start):
        start = os.path.dirname(start)
    p = start
    while True:
        if os.path.isfile(os.path.join(p, "Astro Ranger.exe")) or os.path.isdir(os.path.join(p, "Datas")):
            return p
        parent = os.path.dirname(p)
        if parent == p:
            sys.exit(f"Can't find the AstroRanger game folder from {start}.\n"
                     "Run this from the game folder or pass it with --game.")
        p = parent


def read_hsp(path):
    """Return {file name (lower case): bytes} for an HSP archive."""
    d = open(path, "rb").read()
    if d[:4] != b" PSH":
        raise ValueError(f"{path}: not an HSP archive")
    cnt = struct.unpack_from("<I", d, 8)[0]
    out = {}
    for i in range(cnt):
        e = d[16 + i * 140: 16 + (i + 1) * 140]
        name = e[:128].split(b"\0")[0].decode("cp949").split("\\")[-1].lower()
        cs, us, off = struct.unpack("<III", e[128:140])
        raw = d[off:off + cs]
        out[name] = raw if cs == us else zlib.decompress(raw)
    return out


def cstr(b):
    return b.split(b"\0")[0].decode("cp949", "replace")


def put_str(rec, off, size, s):
    b = s.encode("cp949")
    if len(b) >= size:
        sys.exit(f"Text too long for its field: {s!r}")
    rec[off:off + size] = b + b"\0" * (size - len(b))


# ---------------------------------------------------------------- chart data
def nod_music(nod):
    """Music file named in a .nod chart's header."""
    return nod[4:].split(b"\0")[0].decode("cp949")


def nod_notes(nod):
    """Note count as the song table counts it: chart rows holding a note on one
    of the 4 lanes. Event types 20, 30, 40 and -1 (long-note body ticks and
    markers) don't count. Matches the stored count for 248 of the game's 265
    charts and is within a few notes for most of the rest."""
    p, n = 0x126, 0
    while p + 8 <= len(nod):
        tick, k = struct.unpack_from("<II", nod, p)
        if k > 16:
            break
        ev = [struct.unpack_from("<II", nod, p + 8 + 16 * j) for j in range(k)]
        if any(lane < 4 and kind not in (20, 30, 40, 0xFFFFFFFF) for lane, kind in ev):
            n += 1
        p += 8 + 16 * k
    return n


def max_score(notes):
    """Max score for a note count, the formula behind the table's values."""
    s = sum(min(2620 + 20 * i, 5200) for i in range(1, notes + 1))
    s += sum(1000 * k + 2000 for k in range(1, notes // 10 + 1))
    return s - 14180


def ogg_seconds(ogg):
    i = ogg.find(b"\x01vorbis")
    rate = struct.unpack_from("<I", ogg, i + 12)[0]
    j = ogg.rfind(b"OggS")
    return struct.unpack_from("<q", ogg, j + 6)[0] / rate


# ---------------------------------------------------------------- table
class Table:
    def __init__(self, path):
        self.path = path
        self.d = bytearray(open(path, "rb").read())
        self.count = struct.unpack_from("<I", self.d, COUNT)[0]
        if not 0 < self.count <= CAP:
            sys.exit(f"{path}: unexpected song count {self.count}")

    def rec(self, k):
        return bytearray(self.d[TABLE + k * REC: TABLE + (k + 1) * REC])

    def records(self):
        return [self.rec(k) for k in range(self.count)]

    def set(self, k, r):
        assert len(r) == REC
        self.d[TABLE + k * REC: TABLE + (k + 1) * REC] = r

    def append(self, r):
        if self.count >= CAP:
            sys.exit("The song table is full (500 entries).")
        self.set(self.count, r)
        self.count += 1
        struct.pack_into("<I", self.d, COUNT, self.count)

    def save(self, path):
        open(path, "wb").write(self.d)


def ints(r, n=16):
    return struct.unpack_from(f"<{n}I", r, 0)


def describe(r):
    i = ints(r)
    so = struct.unpack_from("<I", r, 0x850)[0]
    return (f"{i[0]} chart {i[4]:<5} {DIFF.get(i[5], i[5])} lv{i[6]} {i[8]:>3}bpm "
            f"notes {i[10]:<4} {'NEW ' if i[2] == 1 else 'HOT ' if i[2] == 2 else ''}"
            f"{'[Secret Room] ' if so else ''}{cstr(r[0x40:0x144])} / {cstr(r[0x144:0x248])} "
            f"({cstr(r[0x34C:0x450])})")


def estimate_level(recs, diff, notes):
    """Median level of the 7 normal charts of this difficulty with the closest
    note count."""
    pts = []
    for r in recs:
        i = ints(r)
        if struct.unpack_from("<I", r, 0x850)[0] or i[5] != diff:
            continue
        pts.append((abs(i[10] - notes), i[6]))
    lv = sorted(l for _, l in sorted(pts)[:7])
    return lv[len(lv) // 2] if lv else diff * 2


def cmd_list(args):
    t = Table(os.path.join(find_game(args.game), "Datas", "Table", "ARDB.gin"))
    for r in t.records():
        if args.all or not struct.unpack_from("<I", r, 0x850)[0]:
            print(describe(r))
    print(f"{t.count} entries ({CAP} max)")


def cmd_add(args):
    game = find_game(args.game)
    path = os.path.join(game, "Datas", "Table", "ARDB.gin")
    t = Table(path)
    nods = read_hsp(os.path.join(game, "Datas", "Sound", "NOD.hsp"))
    oggs = read_hsp(os.path.join(game, "Datas", "Sound", "BGM.hsp"))
    recs = t.records()
    used_songs = {ints(r)[0] for r in recs}
    used_charts = {ints(r)[4] for r in recs}
    if any(s >= FIRST_NEW_SONG for s in used_songs):
        sys.exit("Songs were already added to this ARDB.gin. Start again from the backup "
                 "(ARDB.gin.bak_songs) or from text/astro_text.py apply.")

    def by_nod(stem):
        for r in recs:
            if cstr(r[0x34C:0x450]).lower().startswith(stem.lower() + "_"):
                return r
        sys.exit(f"No song-table entry uses {stem}_*.nod")

    def by_nod_diff(stem, diff):
        return next(r for r in recs if cstr(r[0x34C:0x450]).lower() == f"{stem}_{DIFF[diff]}.nod".lower())

    def copy_dance(dst, stem):
        src = by_nod(stem)
        dst[0x30:0x40] = src[0x30:0x40]
        dst[0x450:0x850] = src[0x450:0x850]

    next_song, next_chart = FIRST_NEW_SONG, FIRST_NEW_CHART
    added = []

    if not args.no_sv:
        template = None
        for r in recs:
            nod = cstr(r[0x34C:0x450])
            if not (struct.unpack_from("<I", r, 0x850)[0] and nod.startswith("sv_")):
                continue
            n = bytearray(r)
            stem = nod.rsplit("_", 1)[0]
            music = nod_music(nods[nod.lower()])
            if music.lower() not in oggs:
                print(f"skip {nod}: music {music} missing")
                continue
            struct.pack_into("<IIII", n, 0, next_song, 0, 0, 1)
            struct.pack_into("<I", n, 0x10, next_chart)
            put_str(n, 0x40, 0x104, cstr(r[0x40:0x144]) + " [SV]")
            put_str(n, 0x248, 0x104, music)
            dance = SV_DANCE.get(stem)
            if not dance:   # same music as a normal song: use its dances
                dance = next(cstr(x[0x34C:0x450]).rsplit("_", 1)[0] for x in recs
                             if cstr(x[0x248:0x34C]).lower() == music.lower())
            copy_dance(n, dance)
            n[0x850:0x86C] = bytes(0x1C)
            next_song += 1; next_chart += 1
            added.append(n)

    if not args.no_cut:
        for stem, title, artist, genre, dance in CUT_SONGS:
            music = [m for m in oggs if m.startswith(stem.lower() + "_") and m.endswith(".ogg")]
            if not music:
                sys.exit(f"Music for {stem} not found in BGM.hsp")
            music = sorted(music)[0]
            real_music = nod_music(nods[f"{stem}_ez.nod".lower()])
            secs = ogg_seconds(oggs[real_music.lower()])
            bpm = int(round(float(real_music.rsplit("_", 1)[1][:-4])))
            for diff in (1, 2, 3):
                nod = f"{stem}_{DIFF[diff]}.nod"
                notes = nod_notes(nods[nod.lower()])
                level = estimate_level(recs, diff, notes)
                if dance.startswith("06_"):   # same chart as the [UCC] version
                    level = ints(by_nod_diff(dance, diff))[6]
                n = bytearray(REC)
                struct.pack_into("<14I", n, 0, next_song, 0, 0, 1, next_chart, diff,
                                 level,
                                 int(round(secs)), bpm, genre, notes, max_score(notes), 0, 0)
                put_str(n, 0x40, 0x104, title)
                put_str(n, 0x144, 0x104, artist)
                put_str(n, 0x248, 0x104, real_music)
                put_str(n, 0x34C, 0x104, nod)
                copy_dance(n, dance)
                next_chart += 1
                added.append(n)
            next_song += 1

    assert not ({ints(r)[0] for r in added} & used_songs)
    assert not ({ints(r)[4] for r in added} & used_charts)

    if not args.keep_badges:
        for k in range(t.count):
            r = t.rec(k)
            struct.pack_into("<I", r, 8, 0)
            t.set(k, r)
    for r in added:
        t.append(r)
        print("added", describe(r))

    out = args.out or path
    if not args.out:
        bak = path + ".bak_songs"
        if not os.path.exists(bak):
            shutil.copy2(path, bak)
            print(f"backup: {bak}")
    t.save(out)
    print(f"{len(added)} entries added, {t.count} in the table -> {out}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list", help="print the song table")
    p.add_argument("--game"); p.add_argument("--all", action="store_true",
                                             help="include Secret Room entries")
    p.set_defaults(func=cmd_list)
    p = sub.add_parser("add", help="add the cut songs and sv_ charts, remove badges")
    p.add_argument("--game"); p.add_argument("--out")
    p.add_argument("--no-cut", action="store_true"); p.add_argument("--no-sv", action="store_true")
    p.add_argument("--keep-badges", action="store_true")
    p.set_defaults(func=cmd_add)
    a = ap.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()
