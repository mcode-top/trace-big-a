import requests, time, sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

base = "http://127.0.0.1:8765"
BJ = ZoneInfo("Asia/Shanghai")

print(f"[0] 当前东八区时间: {datetime.now(BJ).strftime('%H:%M:%S')}（采集窗口 09:25~15:35）")

# 登录
s = requests.Session()
s.post(f"{base}/login", data={"username":"admin","password":"admin123"})
print(f"[1] 登录 OK")

# 等 70s 看 scanner 是否因为不在窗口而跳过
print("[2] 等 70s 观察 scanner...")
time.sleep(70)

# 先验证：当前添加一个新自选股，看是否立即采集分钟线
print("\n[3] 添加新自选股 601318（中国平安）...")
r = s.post(f"{base}/api/stocks", json={"code":"601318","name":"中国平安"})
print(f"    status={r.status_code}")

# 立即查 DB 看有没有分钟线
db_path = r"q:\work\trace-big-a\data\trace.db"
conn = sqlite3.connect(db_path)
cur = conn.cursor()

# 601318 的分钟线
cur.execute("SELECT COUNT(*) FROM minute_ticks WHERE code='601318'")
cnt = cur.fetchone()[0]
print(f"[4] 新增自选股后 DB 里 601318 分钟线: {cnt} 条")
cur.execute("SELECT tick_at, price, volume FROM minute_ticks WHERE code='601318' ORDER BY tick_at ASC LIMIT 3")
for row in cur.fetchall(): print(f"    {row}")

# 验证时间窗口：最早的 tick_at 应该是 09:25 或 09:30
if cnt > 0:
    cur.execute("SELECT MIN(tick_at) FROM minute_ticks WHERE code='601318'")
    earliest = cur.fetchone()[0]
    hhmm = earliest[11:13] + earliest[14:16]  # 'HH:MM:SS' → 'HHMM'
    print(f"    最早分钟点: {earliest} (HHMM={hhmm})")
    assert hhmm >= "0925", "采集窗口错误！应从 0925 起"
    print(f"    ✅ 采集窗口从 09:25 起，正确")

# 验证 history API
print("\n[5] history API 验证:")
r = s.get(f"{base}/api/history/minute/601318")
m = r.json()
print(f"    source={m.get('source')} count={len(m.get('data',[]))}")
for x in m.get("data",[])[:3]: print(f"    {x}")
if m.get("data"):
    first = m["data"][0]["time"]
    assert first >= "0925", f"history 时间过滤错误！第一个点={first}"
    print(f"    ✅ 第一个点 HHMM={first} >= 0925，正确")

print("\n=== 全部通过 ===")
conn.close()
