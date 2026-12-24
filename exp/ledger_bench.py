"""台帳の新規作成1回あたりの時間を、置き場所ごとに測る（計測用。mergeしない）。"""
import os, resource, shutil, sys, tempfile, time
sys.path.insert(0, "mcs")
import _mcs_path  # noqa: F401
import ledger
for label, parent in (item.split("=", 1) for item in sys.argv[1:]):
    d = tempfile.mkdtemp(dir=parent)
    wall, cpu = [], []
    for i in range(12):
        a, c = time.perf_counter(), time.process_time()
        store = ledger.Ledger(os.path.join(d, f"l{i}.db")); store.db.close()
        wall.append(time.perf_counter() - a); cpu.append(time.process_time() - c)
    wall.sort(); cpu.sort()
    print(f"LEDGERBENCH {label}: wall p50 {wall[6]*1e3:.0f}ms max {wall[-1]*1e3:.0f}ms cpu p50 {cpu[6]*1e3:.0f}ms", flush=True)
    shutil.rmtree(d)
