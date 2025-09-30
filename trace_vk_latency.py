#!/usr/bin/env python3
from bcc import BPF

TARGET = "/opt/cixgpu-pro/lib/aarch64-linux-gnu/libmali.so.0.53.0"
FUNCS = [
    "vkQueueSubmit",
    "vkCmdPipelineBarrier",
    "vkCmdDraw",
]

BPF_PROGRAM_TEMPLATE = r"""
#include <uapi/linux/ptrace.h>
#include <linux/bpf.h>

#ifndef SEC
#define SEC(NAME) __attribute__((section(NAME), used))
#endif

BPF_HASH(total_ns, u32, u64);
BPF_HASH(call_cnt, u32, u64);
char LICENSE[] SEC("license") = "GPL";

static __always_inline void update_stats(u32 func_id, u64 delta) {
    u64 new_total = delta;
    u64 *total = total_ns.lookup(&func_id);
    if (total) {
        new_total += *total;
    }
    total_ns.update(&func_id, &new_total);

    u64 new_cnt = 1;
    u64 *cnt = call_cnt.lookup(&func_id);
    if (cnt) {
        new_cnt += *cnt;
    }
    call_cnt.update(&func_id, &new_cnt);
}

{{MAP_DECLS}}

{{PROBE_DECLS}}
"""

map_decls = []
probe_decls = []
for idx, _ in enumerate(FUNCS, start=1):
    map_decls.append(f"BPF_HASH(start_ts_{idx}, u64, u64);\n")
    probe_decls.append(
        f"int trace_enter_{idx}(struct pt_regs *ctx) {{\n"
        f"    u64 pid_tgid = bpf_get_current_pid_tgid();\n"
        f"    u64 ts = bpf_ktime_get_ns();\n"
        f"    start_ts_{idx}.update(&pid_tgid, &ts);\n"
        f"    return 0;\n"
        f"}}\n\n"
        f"int trace_exit_{idx}(struct pt_regs *ctx) {{\n"
        f"    u64 pid_tgid = bpf_get_current_pid_tgid();\n"
        f"    u64 *tsp = start_ts_{idx}.lookup(&pid_tgid);\n"
        f"    if (!tsp) {{\n"
        f"        return 0;\n"
        f"    }}\n"
        f"    u64 delta = bpf_ktime_get_ns() - *tsp;\n"
        f"    start_ts_{idx}.delete(&pid_tgid);\n"
        f"    update_stats({idx}, delta);\n"
        f"    return 0;\n"
        f"}}\n"
    )

bpf_program = (
    BPF_PROGRAM_TEMPLATE.replace("{{MAP_DECLS}}", "\n".join(map_decls))
    .replace("{{PROBE_DECLS}}", "\n".join(probe_decls))
)
b = BPF(text=bpf_program)

for idx, func in enumerate(FUNCS, start=1):
    b.attach_uprobe(name=TARGET, sym=func, fn_name=f"trace_enter_{idx}")
    b.attach_uretprobe(name=TARGET, sym=func, fn_name=f"trace_exit_{idx}")

print("Tracing (Ctrl-C to stop)...")
try:
    b.trace_print()
except KeyboardInterrupt:
    pass

print("\nPer-function latency summary:")
total_ns_table = {k.value: v.value for k, v in b.get_table("total_ns").items()}
call_cnt_table = {k.value: v.value for k, v in b.get_table("call_cnt").items()}

for idx, func in enumerate(FUNCS, start=1):
    total = total_ns_table.get(idx, 0)
    cnt = call_cnt_table.get(idx, 0)
    avg = (total / cnt) if cnt else 0
    print(
        f"{func:>25}: calls={cnt:6d} total={total/1e6:9.3f} ms avg={avg/1e3:8.3f} us"
    )