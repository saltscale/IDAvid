"""
vid2ida_graph_asm2.py

KEY SCALING CONTROL:
- --tile N : collapse NxN pixels into 1 graph node (AVERAGE brightness).
  This is REQUIRED for "many frames". high resolution source videos are impossible without huge tiling.

This is a combination of 3 completely different versions idk if this works with all configutations I just souce'd from VCVars on windows and ran it and it worked fine with FASM
"""

import argparse
import glob
import os
import shutil
import subprocess
from typing import Tuple
import sys
from multiprocessing import Pool, cpu_count

WS = {b" ", b"\t", b"\r", b"\n"}

def read_pgm_p5(path: str) -> Tuple[int, int, int, bytes]:
    with open(path, "rb") as f:
        magic = f.readline().strip()
        if magic != b"P5":
            raise ValueError(f"{path}: expected P5 PGM, got {magic!r}")

        def next_token():
            while True:
                line = f.readline()
                if not line:
                    raise ValueError(f"{path}: EOF in header")
                line = line.strip()
                if not line or line.startswith(b"#"):
                    continue
                return line

        wh = next_token().split()
        if len(wh) == 2:
            w, h = map(int, wh)
        else:
            w = int(wh[0])
            h = int(next_token())

        maxv = int(next_token())
        if maxv <= 0 or maxv > 255:
            raise ValueError(f"{path}: only 8-bit PGM supported (maxv={maxv})")

        # skip whitespace until first pixel byte
        b = f.read(1)
        while b in WS:
            b = f.read(1)
        if not b:
            raise ValueError(f"{path}: missing raster data")

        remaining = f.read(w * h - 1)
        data = b + remaining
        if len(data) != w * h:
            raise ValueError(f"{path}: insufficient pixel data (got {len(data)}, expected {w*h})")

        return w, h, maxv, data

# brightness / tiling

def tile_average(pix: bytes, w: int, h: int, tx: int, ty: int, tw: int, th: int) -> int:
    """
    Average pixel value over tile rectangle [tx:tx+tw) x [ty:ty+th).
    Returns 0..255.
    """
    s = 0
    count = 0
    for y in range(ty, ty + th):
        row = y * w
        for x in range(tx, tx + tw):
            s += pix[row + x]
            count += 1
    return int(round(s / max(1, count)))

def pix_to_fill(v: int, maxv: int, max_fill: int, gamma: float) -> int:
    """
    Map brightness to fill:
      v=0 black -> max_fill
      v=maxv white -> 0
    Gamma applies to normalized brightness before inversion.
    """
    # normalize 0..1
    n = v / maxv
    if gamma != 1.0:
        n = n ** gamma
    inv = 1.0 - n
    return int(round(inv * max_fill))

# gen asm

# more spacing between nodes
def wide_inst() -> str:
    return "lea rax, [rax + rcx*4 + 0x12345678]"

def filler_times(count: int) -> str:
    # compress N nops into `times N nop`
    if count <= 0:
        return ""
    return f"\n\ttimes {count} nop"

def node_label(frame_i: int, x: int, y: int) -> str:
    x_str = f"L{abs(x)}" if x < 0 else str(x)
    y_str = f"T{abs(y)}" if y < 0 else str(y)
    return f"f{frame_i:06d}_n{x_str}_{y_str}"

def emit_node(frame_i: int, x: int, y: int, fill: int, next_lbl: str) -> str:
    lbl = node_label(frame_i, x, y)
    # one wide inst + times n nop + jmp
    return (
        f"{lbl}:\n"
        f"\t{wide_inst()}"
        f"{filler_times(fill)}\n"
        f"\tjmp {next_lbl}\n\n"
    )

def emit_frame_func(frame_i: int, gw: int, gh: int, fills_2d, max_fill: int, syntax: str = "yasm") -> str:
    """
    gw x gh nodes for content, plus 1-cell border around entire frame.

    rn, border cells are black (max_fill) to prevent white mixing with background.
    grid total: (gw+2) x (gh+2)
    """

    done_lbl = f"frame_{frame_i:06d}_done"
    switch_lbl = f"frame_{frame_i:06d}_switch"
    
    out = []
    
    # function label and entry - go directly to switch table
    out.append(f"frame_{frame_i:06d}:\n")
    out.append("\tpush rbp\n\tmov rbp, rsp\n")
    out.append("\txor rax, rax\n")
    
    if syntax == "fasm":
        out.append(f"\tlea rbx, [{switch_lbl}]\n")
        out.append("\tjmp qword [rbx + rax*8]\n\n")
    else:
        out.append(f"\tlea rbx, [rel {switch_lbl}]\n")
        out.append("\tjmp [rbx + rax*8]\n\n")
    
    # COLUMNS: each column is a complete vertical chain from top border to bottom border ... creates (gw+2) parallel columns for proper 2D grid
    
    # left border column (x=-1): full height (top and bottom borders included)

    # top border cell
    fill = max_fill
    next_lbl = node_label(frame_i, -1, 0) if gh > 0 else node_label(frame_i, -1, gh)
    out.append(emit_node(frame_i, -1, -1, fill, next_lbl))

    # content cells
    for y in range(gh):
        fill = max_fill
        next_lbl = node_label(frame_i, -1, y + 1) if y < gh - 1 else node_label(frame_i, -1, gh)
        out.append(emit_node(frame_i, -1, y, fill, next_lbl))

    # bottom border cell
    fill = max_fill
    out.append(emit_node(frame_i, -1, gh, fill, done_lbl))
    
    # content columns (x=0 to gw-1)
    for x in range(gw):
        # tbc
        fill = max_fill
        next_lbl = node_label(frame_i, x, 0) if gh > 0 else node_label(frame_i, x, gh)
        out.append(emit_node(frame_i, x, -1, fill, next_lbl))
        # cc
        for y in range(gh):
            fill = fills_2d[y][x]
            next_lbl = node_label(frame_i, x, y + 1) if y < gh - 1 else node_label(frame_i, x, gh)
            out.append(emit_node(frame_i, x, y, fill, next_lbl))
        # bottom border cell
        fill = max_fill
        out.append(emit_node(frame_i, x, gh, fill, done_lbl))
    
    # right border column (x=gw): full height
    # ttop bc
    fill = max_fill
    next_lbl = node_label(frame_i, gw, 0) if gh > 0 else node_label(frame_i, gw, gh)
    out.append(emit_node(frame_i, gw, -1, fill, next_lbl))
    # cc
    for y in range(gh):
        fill = max_fill
        next_lbl = node_label(frame_i, gw, y + 1) if y < gh - 1 else node_label(frame_i, gw, gh)
        out.append(emit_node(frame_i, gw, y, fill, next_lbl))
    # bottom bc
    fill = max_fill
    out.append(emit_node(frame_i, gw, gh, fill, done_lbl))
    
    out.append(f"{done_lbl}:\n")
    out.append("\tpop rbp\n\tret\n\n")
    
    # (switch table) entry point for each column at y=-1 (top border)
    out.append(f"{switch_lbl}:\n")
    for x in range(-1, gw + 1):
        out.append(f"\tdq {node_label(frame_i, x, -1)}\n")
    out.append("\n")
    
    return "".join(out)

# for ida sub names
def write_def(def_path: str, nframes: int):
    with open(def_path, "w", encoding="utf-8") as f:
        f.write("EXPORTS\n")
        f.write("_start\n")
        for i in range(nframes):
            f.write(f"frame_{i:06d}\n")

# tool detection / build

def run(cmd):
    print(">", " ".join(cmd))
    subprocess.check_call(cmd)

def which_or_die(name: str) -> str:
    p = shutil.which(name)
    if not p:
        raise SystemExit(f"Missing tool on PATH: {name}")
    return p

def is_msvc_clang(compiler_path: str) -> bool:
    p = compiler_path.lower().replace("/", "\\")
    return "\\vc\\tools\\llvm\\" in p

def assemble_file(asm_path: str, assembler: str) -> str:
    """Assemble single ASM file, return object/exe path."""
    if assembler == "fasm":
        with open(asm_path, 'r') as f:
            first_line = f.readline()
            if "MS64 COFF" in first_line or "MS COFF" in first_line:
                # object file for linking
                obj = os.path.splitext(asm_path)[0] + ".obj"
                run(["fasm", asm_path, obj])
                return obj
            else:
                # complete executable
                exe = os.path.splitext(asm_path)[0] + ".exe"
                run(["fasm", asm_path, exe])
                return exe
    
    obj = os.path.splitext(asm_path)[0] + ".obj"
    if assembler == "yasm":
        run(["yasm", "-f", "win64", asm_path, "-o", obj])
    else: # never use nasm. it is impossibly slow.
        run(["nasm", "-f", "win64", asm_path, "-o", obj])
    
    return obj

def assemble_parallel(asm_files: list, assembler: str, nproc: int) -> list:
    with Pool(nproc) as pool:
        objs = pool.starmap(assemble_file, [(f, assembler) for f in asm_files])
    return objs

def build_windows(out_asm: str, out_bin: str, def_file: str, assembler: str, parallel: int):
    which_or_die(assembler)
    
    base = os.path.splitext(out_asm)[0]
    split_files = sorted(glob.glob(f"{base}_*.asm"))
    
    # fasm with split files: assemble in parallel, then link
    if assembler == "fasm" and split_files:
        print(f"Assembling {len(split_files)+1} files with FASM in parallel ({parallel} processes)...")
        # Assemble split files to COFF objects
        objs = assemble_parallel([out_asm] + split_files, assembler, parallel)
        # Link with MinGW (FASM COFF objects work with MinGW)
        cc = shutil.which("gcc") or shutil.which("x86_64-w64-mingw32-gcc")
        if not cc:
            raise SystemExit("Need gcc/MinGW for linking FASM COFF objects")
        run([cc, "-nostdlib", "-Wl,-e,_start", "-Wl,-subsystem,console",
             def_file, "-o", out_bin] + objs)
        print(f"Linked {out_bin} from {len(objs)} object files")
        return
    
    # fasm single file: generates complete executable directly
    if assembler == "fasm":
        print(f"Assembling with FASM (generates EXE directly)...")
        run(["fasm", out_asm, out_bin])
        print(f"FASM generated {out_bin} directly (no linking step)")
        return
    
    # nasm/yasm: assemble to object files, then link
    if split_files:
        print(f"Assembling {len(split_files)} files in parallel ({parallel} processes)...")
        objs = assemble_parallel(split_files, assembler, parallel)
    else:
        obj = assemble_file(out_asm, assembler)
        objs = [obj]
        
    candidates = ["x86_64-w64-mingw32-gcc", "x86_64-w64-mingw32-clang", "gcc", "clang", "clang-cl", "clang", "cl"]

    cc_path = None
    cc_name = None
    for c in candidates:
        p = shutil.which(c)
        if p:
            cc_path, cc_name = p, c
            break
    if not cc_path:
        raise SystemExit("No compiler found on PATH (need clang-cl/clang/gcc).")

    # msvc link path
    if cc_name == "clang-cl" or (cc_name == "clang" and is_msvc_clang(cc_path)) or cc_name == "cl":
        link = shutil.which("lld-link") or shutil.which("link")
        if not link:
            raise SystemExit("MSVC toolchain detected but no lld-link/link.exe on PATH. Run vcvars / Dev Prompt.")
        run([
            link,
            "/nologo",
            "/subsystem:console",
            "/entry:_start",
            "/nodefaultlib",
            f"/def:{def_file}",
            f"/out:{out_bin}",
        ] + objs)
        return

    # MinGW-style driver path
    run([
        cc_path,
        "-nostdlib",
        "-Wl,-e,_start",
        "-Wl,-subsystem,console",
        def_file,
        "-o", out_bin,
    ] + objs)

def build_elf64(out_asm: str, out_bin: str, assembler: str, parallel: int):
    which_or_die(assembler)
    
    base = os.path.splitext(out_asm)[0]
    split_files = sorted(glob.glob(f"{base}_*.asm"))
    
    if split_files:
        print(f"Assembling {len(split_files)} files in parallel ({parallel} processes)...")
        objs = assemble_parallel(split_files, assembler, parallel)
    else:
        if assembler == "fasm":
            run(["fasm", out_asm, base + ".o"])
        elif assembler == "yasm":
            run(["yasm", "-f", "elf64", out_asm, "-o", base + ".o"])
        else:
            run(["nasm", "-f", "elf64", out_asm, "-o", base + ".o"])
        objs = [base + ".o"]
    
    cc = shutil.which("gcc") or shutil.which("clang")
    if not cc:
        raise SystemExit("Need gcc or clang on PATH for ELF64 linking.")
    run([cc, "-nostdlib", "-Wl,-e,_start", "-o", out_bin] + objs)

def compute_frame_fills(pgm_path: str, tile: int, max_fill: int, gamma: float):
    w, h, maxv, pix = read_pgm_p5(pgm_path)
    # graph resolution (tile grid)
    gw = (w + tile - 1) // tile
    gh = (h + tile - 1) // tile

    fills = [[0] * gw for _ in range(gh)]
    for gy in range(gh):
        ty = gy * tile
        th = min(tile, h - ty)
        for gx in range(gw):
            tx = gx * tile
            tw = min(tile, w - tx)
            avg = tile_average(pix, w, h, tx, ty, tw, th)
            fills[gy][gx] = pix_to_fill(avg, maxv, max_fill, gamma)
    return (w, h, maxv, gw, gh, fills)

def generate_asm_header(nframes: int, rodata_section: str, syntax: str) -> str:
    """generate asm header (format, globals, sections)."""
    parts = []
    
    if syntax == "fasm":
        # fasm: generate complete pe64 executable directly
        parts.append("format PE64 CONSOLE\n")
        parts.append("entry _start\n\n")
    else:
        parts.append("default rel\n")
        parts.append("global _start\n")
        parts.append("global " + ", ".join([f"frame_{i:06d}" for i in range(nframes)]) + "\n\n")
    
    if syntax == "fasm":
        parts.append("section '.rdata' readable\n")
    else:
        parts.append(f"section {rodata_section}\n")
    
    parts.append("frames_table:\n")
    for i in range(nframes):
        parts.append(f"\tdq frame_{i:06d}\n")
    parts.append("\n")
    
    if syntax == "fasm":
        parts.append("section '.text' code executable\n\n")
    else:
        parts.append("section .text\n")
        parts.append("\n")
    
    # _start entrypoint
    parts.append("_start:\n")
    if syntax == "fasm":
        parts.append("\tlea rax, [frames_table]\n")
    else:
        parts.append("\tlea rax, [rel frames_table]\n")
    parts.append("\tjmp frame_000000\n\n")
    
    return "".join(parts)

def generate_asm_split(out_asm: str, frames, max_fill: int, gamma: float, tile: int, rodata_section: str, syntax: str, frames_per_file: int):
    """Generate multiple ASM files for parallel assembly (works around FASM memory limits)."""
    w0, h0, maxv0, gw0, gh0, fills0 = compute_frame_fills(frames[0], tile, max_fill, gamma)
    nframes = len(frames)
    base = os.path.splitext(out_asm)[0]
    
    print(f"Splitting {nframes} frames into files of {frames_per_file} frames each...")
    
    # generate split files
    file_count = (nframes + frames_per_file - 1) // frames_per_file
    for file_idx in range(file_count):
        start_frame = file_idx * frames_per_file
        end_frame = min(start_frame + frames_per_file, nframes)
        split_asm = f"{base}_{file_idx:04d}.asm"
        
        parts = []
        
        # for fasm split files, make them linkable object files
        if syntax == "fasm":
            parts.append("format MS64 COFF\n")
            for i in range(start_frame, end_frame):
                parts.append(f"public frame_{i:06d}\n")
            parts.append("\nsection '.text' code readable executable\n\n")
        else:
            parts.append("default rel\n")
            for i in range(start_frame, end_frame):
                parts.append(f"global frame_{i:06d}\n")
            parts.append("\nsection .text\n\n")
        
        # emit frames for this file
        for i in range(start_frame, end_frame):
            w, h, maxv, gw, gh, fills = compute_frame_fills(frames[i], tile, max_fill, gamma)
            if (w, h) != (w0, h0):
                raise SystemExit(f"Size mismatch: {frames[i]} is {w}x{h}, expected {w0}x{h0}")
            parts.append(f"; ---- frame {i:06d} ----\n")
            parts.append(emit_frame_func(i, gw, gh, fills, max_fill, syntax))
        
        with open(split_asm, "w", encoding="utf-8", newline="\n") as f:
            f.write("".join(parts))
        print(f"  Wrote {split_asm} (frames {start_frame}-{end_frame-1})")
    
    # generate main file with _start and frames_table
    parts = []
    if syntax == "fasm":
        parts.append("format MS64 COFF\n")
        parts.append("public _start\n")
        # FASM requires separate extrn for each symbol
        for i in range(nframes):
            parts.append(f"extrn frame_{i:06d}\n")
        parts.append("\n")
        parts.append("section '.rdata' readable\n")
    else:
        parts.append("default rel\n")
        parts.append("global _start\n")
        parts.append("extern " + ", ".join([f"frame_{i:06d}" for i in range(nframes)]) + "\n\n")
        parts.append(f"section {rodata_section}\n")
    
    parts.append("frames_table:\n")
    for i in range(nframes):
        parts.append(f"\tdq frame_{i:06d}\n")
    parts.append("\n")
    
    if syntax == "fasm":
        parts.append("section '.text' code readable executable\n\n")
    else:
        parts.append("section .text\n\n")
    
    parts.append("_start:\n")
    if syntax == "fasm":
        parts.append("\tlea rax, [frames_table]\n")
    else:
        parts.append("\tlea rax, [rel frames_table]\n")
    parts.append("\tjmp frame_000000\n")
    
    with open(out_asm, "w", encoding="utf-8", newline="\n") as f:
        f.write("".join(parts))
    
    print(f"Wrote {out_asm} (main file with _start and table)")
    print(f"Generated {file_count + 1} total files for parallel assembly")
    return nframes, (w0, h0), (gw0, gh0)

def generate_asm(out_asm: str, frames, max_fill: int, gamma: float, tile: int, rodata_section: str, syntax: str = "yasm", frames_per_file: int = 0):
    # base resolution from first frame
    w0, h0, maxv0, gw0, gh0, fills0 = compute_frame_fills(frames[0], tile, max_fill, gamma)

    nframes = len(frames)

    # I could fix FASM memory limit error... didn't read docs don't care... just splitting the files works... don't wanna know if there is a better solution and this is ghetto af
    if frames_per_file > 0 and nframes > frames_per_file:
        return generate_asm_split(out_asm, frames, max_fill, gamma, tile, rodata_section, syntax, frames_per_file)

    # single file generation
    parts = []
    parts.append(generate_asm_header(nframes, rodata_section, syntax))

    # first frame
    parts.append(f"; ---- frame {0:06d} (src {w0}x{h0}, graph {gw0}x{gh0}, tile={tile}) ----\n")
    parts.append(emit_frame_func(0, gw0, gh0, fills0, max_fill, syntax))

    # remaining frames
    for i, fp in enumerate(frames[1:], start=1):
        w, h, maxv, gw, gh, fills = compute_frame_fills(fp, tile, max_fill, gamma)
        if (w, h) != (w0, h0):
            raise SystemExit(f"Size mismatch: {fp} is {w}x{h}, expected {w0}x{h0}")
        if (gw, gh) != (gw0, gh0):
            raise SystemExit(f"Graph size mismatch: {fp} produced {gw}x{gh}, expected {gw0}x{gh0}")

        parts.append(f"; ---- frame {i:06d} (src {w}x{h}, graph {gw}x{gh}, tile={tile}) ----\n")
        parts.append(emit_frame_func(i, gw, gh, fills, max_fill, syntax))

    with open(out_asm, "w", encoding="utf-8", newline="\n") as f:
        f.write("".join(parts))

    print(f"Wrote {out_asm} with {nframes} frames. Source: {w0}x{h0}. Graph: {gw0}x{gh0}. tile={tile}, max_fill={max_fill}, gamma={gamma}")
    return nframes, (w0, h0), (gw0, gh0)

# startup

def main():
    ap = argparse.ArgumentParser(
        description="Convert video frames (PGM) to IDA-compatible graph assembly code",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter
    )
    ap.add_argument("--frames_glob", default="frames/*.pgm", 
                    help="glob pattern to match input frame files")
    ap.add_argument("--out_asm", default="video_graph.asm",
                    help="output assembly file name")
    ap.add_argument("--out_dir", default="", 
                    help="output directory for all generated files (default: current dir)")
    ap.add_argument("--max_frames", type=int, default=0, 
                    help="maximum number of frames to process (0=all)")
    ap.add_argument("--max_fill", type=int, default=10, 
                    help="max filler NOPs per node (controls brightness/darkness)")
    ap.add_argument("--gamma", type=float, default=1.0, 
                    help="gamma correction for brightness (e.g. 1.6 for darker)")
    ap.add_argument("--tile", type=int, default=1, 
                    help="tile size: NxN pixels averaged per node (REQUIRED for large resolutions)")
    ap.add_argument("--assembler", choices=["nasm", "yasm", "fasm"], default="yasm", 
                    help="assembler to use (fasm recommended for speed)")
    ap.add_argument("--parallel", type=int, default=0, 
                    help="parallel assembly jobs (0=auto detect CPUs, 1=serial)")
    ap.add_argument("--frames_per_file", type=int, default=0, 
                    help="split into multiple ASM files for parallel build (0=single file, recommended: 100)")
    ap.add_argument("--build", action="store_true",
                    help="assemble and link after generating ASM")
    ap.add_argument("--toolchain", choices=["windows", "elf64"], default="windows",
                    help="target platform")
    ap.add_argument("--out_bin", default="",
                    help="output binary name (default: same as out_asm with .exe)")
    args = ap.parse_args()

    frames = sorted(glob.glob(args.frames_glob))
    if not frames:
        raise SystemExit(f"ERROR: No frames matched pattern: {args.frames_glob!r}")
    
    if args.max_frames and args.max_frames > 0:
        frames = frames[: args.max_frames]
    
    total_frames = len(frames)
    print(f"Processing {total_frames} frame(s)")

    if args.tile <= 0:
        raise SystemExit("ERROR: --tile must be >= 1")
    
    # Validate frames_per_file
    if args.frames_per_file > 0 and args.frames_per_file > total_frames:
        raise SystemExit(f"ERROR: --frames_per_file ({args.frames_per_file}) cannot exceed total frames ({total_frames})")

    # WARNING for absurd configs
    # estimate nodes per frame based on first file header quickly by reading first frame only
    w0, h0, _, _ = read_pgm_p5(frames[0])
    gw_est = (w0 + args.tile - 1) // args.tile
    gh_est = (h0 + args.tile - 1) // args.tile
    nodes_per_frame = gw_est * gh_est
    if nodes_per_frame > 20000:
        print(f"[WARN] graph nodes/frame ~ {nodes_per_frame:,}. This will be VERY slow in IDA/NASM.", file=sys.stderr)
        print(f"       Increase --tile (e.g. 16/32/64) or reduce resolution.", file=sys.stderr)

    ro = ".rdata" if args.toolchain == "windows" else ".rodata"
    syntax = "fasm" if args.assembler == "fasm" else "yasm"
    
    parallel_jobs = args.parallel if args.parallel > 0 else cpu_count()

    # output dir
    if args.out_dir:
        os.makedirs(args.out_dir, exist_ok=True)
        out_asm = os.path.join(args.out_dir, os.path.basename(args.out_asm))
        print(f"Output directory: {args.out_dir}")
    else:
        out_asm = args.out_asm

    nframes, src_wh, graph_wh = generate_asm(
        out_asm=out_asm,
        frames=frames,
        max_fill=int(args.max_fill),
        gamma=float(args.gamma),
        tile=int(args.tile),
        rodata_section=ro,
        syntax=syntax,
        frames_per_file=args.frames_per_file,
    )

    if args.toolchain == "windows":
        def_path = os.path.splitext(out_asm)[0] + ".def"
        write_def(def_path, nframes)
        print(f"Wrote {def_path} (exports) to preserve frame names in IDA.")

    if not args.build:
        return

    if args.out_bin:
        out_bin = os.path.join(args.out_dir, args.out_bin) if args.out_dir else args.out_bin
    else:
        out_bin = os.path.splitext(out_asm)[0] + (".exe" if args.toolchain == "windows" else "")

    if args.toolchain == "windows":
        build_windows(out_asm, out_bin, os.path.splitext(out_asm)[0] + ".def", assembler=args.assembler, parallel=parallel_jobs)
    else:
        build_elf64(out_asm, out_bin, assembler=args.assembler, parallel=parallel_jobs)

    print(f"Built {out_bin} (entry=_start, no CRT).")

if __name__ == "__main__":
    main()
