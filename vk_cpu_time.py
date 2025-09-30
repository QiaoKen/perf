#!/usr/bin/env python3
import argparse, subprocess, sys, re
from collections import Counter

VK_RE_DEFAULT = r"^vk[A-Za-z0-9_]*$"
HEADER_TIME_RE = re.compile(r"([0-9]+\.[0-9]+):")

def run_cmd(cmd):
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
    for line in p.stdout:
        yield line.rstrip("\n")
    rc = p.wait()
    if rc != 0:
        sys.exit(f"[ERR] command failed ({rc}): {' '.join(cmd)}")

def parse_line_single(line):
    # 期望: "<time> <ip> <sym> (<dso>)"
    m = re.match(r"^\s*([0-9]+\.[0-9]+)\s+(.*)$", line)
    if not m: return None
    t = float(m.group(1))
    rest = m.group(2).strip()
    lpar = rest.rfind("("); rpar = rest.rfind(")")
    if lpar != -1 and rpar != -1 and rpar > lpar:
        dso = rest[lpar+1:rpar].strip()
        mid = rest[:lpar].strip()
    else:
        dso = ""
        mid = rest
    parts = mid.split()
    if len(parts) < 2:  # 没有 sym
        return (t, "", dso)
    ip, sym = parts[0], parts[1]
    return (t, sym, dso)

def pass_single_line(perfdata, dso_contains, vk_pat):
    fields = ["time","ip","sym","dso"]
    lines = run_cmd(["perf","script","-i",perfdata,"-F",",".join(fields)])
    first = last = None
    total = 0
    cnt = Counter()
    for line in lines:
        rec = parse_line_single(line)
        if not rec: continue
        t, sym, dso = rec
        if first is None: first = t
        last = t
        total += 1
        if dso_contains and dso_contains not in dso:
            continue
        if sym and vk_pat.match(sym):
            cnt[sym] += 1
    return first, last, total, cnt

def pass_stack_blocks(perfdata, dso_contains, vk_pat):
    # 解析“块格式”：一行 "  <time>:"，随后若干栈帧行，空行分隔
    lines = run_cmd(["perf","script","-i",perfdata])
    blk_time = None
    first = last = None
    total = 0
    cnt = Counter()
    # 帧行示例: "      ffffffff... vkQueueSubmit (/usr/lib/.../libvulkan.so.1)"
    frame_re = re.compile(r"^\s*[0-9a-fx]+\s+([^\s].*?)(?:\s+\((.*?)\))?$")
    for raw in lines:
        line = raw.rstrip()
        # 头部行可能包含 comm/pid 等信息，只要能提取到时间戳即可视为新样本
        mtime = HEADER_TIME_RE.search(line)
        if mtime and not frame_re.match(line):
            try:
                blk_time = float(mtime.group(1))
            except ValueError:
                blk_time = None
            else:
                if first is None:
                    first = blk_time
                last = blk_time
                total += 1
                continue
        if not line:  # 块结束
            blk_time = None
            continue
        if blk_time is None:
            continue  # 非样本块内的其他输出
        mfr = frame_re.match(line)
        if not mfr: 
            continue
        sym = mfr.group(1) or ""
        dso = mfr.group(2) or ""
        if dso_contains and dso_contains not in dso:
            continue
        # sym 可能带 "+0xNN" 或空格，截取到第一个空格/加号前
        sym = sym.split("+")[0].split()[0]
        if vk_pat.match(sym):
            cnt[sym] += 1
    return first, last, total, cnt

def main():
    ap = argparse.ArgumentParser(description="Estimate CPU time spent in Vulkan APIs from perf.data (sampling-based).")
    ap.add_argument("--input","-i", default="perf.data", help="perf.data 文件路径")
    ap.add_argument("--regex", default=VK_RE_DEFAULT, help="匹配 API 的正则（默认以 vk 开头）")
    ap.add_argument("--dso-contains", default="", help="仅统计 dso 名称包含该子串的样本（可筛选 loader/ICD）")
    ap.add_argument("--min-samples", type=int, default=1, help="过滤样本数小于该阈值的 API")
    ap.add_argument("--top", type=int, default=50, help="显示前 N 个")
    args = ap.parse_args()

    vk_pat = re.compile(args.regex)

    # 尝试单行格式
    first, last, total, cnt = pass_single_line(args.input, args.dso_contains, vk_pat)

    # 若完全没解析到，则回退到块格式
    if first is None or last is None or total == 0:
        first, last, total, cnt = pass_stack_blocks(args.input, args.dso_contains, vk_pat)

    if first is None or last is None or total == 0:
        sys.exit("[ERR] 没有解析到样本。请确认 perf.data 是采样录到的，并确保 `perf script` 在此机器可用。")

    window_ms = max(0.0, (last - first) * 1000.0)
    per_sample_ms = (window_ms / total) if total else 0.0
    total_vk_samples = sum(cnt.values())
    total_vk_ms = total_vk_samples * per_sample_ms
    pct_vk_over_total = (total_vk_samples / total * 100.0) if total else 0.0

    print("=== Vulkan API CPU-time (sampling-based) ===")
    print(f"Input: {args.input}")
    print(f"Window: {window_ms:.3f} ms   Total samples: {total}")
    print(f"Per-sample: {per_sample_ms:.6f} ms")
    if args.dso_contains:
        print(f"DSO filter: contains '{args.dso_contains}'")
    print(f"\nEstimated TOTAL in vk*: {total_vk_ms:.3f} ms "
          f"({total_vk_samples} samples, {pct_vk_over_total:.2f}% of total CPU time)\n")

    rows = []
    for api, c in cnt.items():
        if c < args.min_samples: 
            continue
        ms = c * per_sample_ms
        pct = (c / total * 100.0) if total else 0.0
        rows.append((ms, pct, c, api))
    rows.sort(key=lambda x: x[0], reverse=True)
    if args.top > 0:
        rows = rows[:args.top]

    print(f"{'rank':>4}  {'ms(est.)':>12}  {'%total':>7}  {'samples':>8}  API")
    for i, (ms, pct, c, api) in enumerate(rows, 1):
        print(f"{i:4d}  {ms:12.3f}  {pct:6.2f}%  {c:8d}  {api}")
    if not rows:
        print("(no matching APIs)")

    print("\n[Note]")
    print("- 这是一种基于采样的 CPU 时间估计；不包含 GPU 执行时间。")
    print("- 若要逐次调用的“真实时长”，请改用 uprobes 对具体 vk* 函数挂入口/返回探针。")

if __name__ == "__main__":
    main()
