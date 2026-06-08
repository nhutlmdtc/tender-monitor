import sqlite3

conn = sqlite3.connect("tenders.db")

print("=" * 60)
print("1. TÌM GÓI THEO notify_no_short (IB code)")
print("=" * 60)
rows = conn.execute("""
    SELECT notify_no, notify_no_short, notify_id, 
           prov_name, passed_filter, filter_reason
    FROM tenders
    WHERE notify_no_short IN ('IB2600264477', 'IB2600264462')
""").fetchall()

if rows:
    for r in rows:
        print(f"  notify_no       : {r[0]}")
        print(f"  notify_no_short : {r[1]}")
        print(f"  notify_id       : {r[2]}")
        print(f"  prov_name       : {r[3]}")
        print(f"  passed_filter   : {r[4]}")
        print(f"  filter_reason   : {r[5]}")
        print()
else:
    print("  KHÔNG TÌM THẤY — gói chưa vào DB hoặc bị REPLACE mất")

print("=" * 60)
print("2. KIỂM TRA notify_no TRÙNG KHÔNG")
print("=" * 60)
rows2 = conn.execute("""
    SELECT notify_no, COUNT(*) as cnt, 
           GROUP_CONCAT(notify_no_short, ' | ') as ib_codes,
           GROUP_CONCAT(prov_name, ' | ') as provinces
    FROM tenders
    GROUP BY notify_no 
    HAVING cnt > 1
    LIMIT 20
""").fetchall()

if rows2:
    print("  CÓ TRÙNG notify_no:")
    for r in rows2:
        print(f"  notify_no : {r[0]}")
        print(f"  Số lượng  : {r[1]}")
        print(f"  IB codes  : {r[2]}")
        print(f"  Tỉnh      : {r[3]}")
        print()
else:
    print("  Không có notify_no trùng trong DB hiện tại")

print("=" * 60)
print("3. XEM notify_no CỦA GÓI VĨNH LONG")
print("=" * 60)
row3 = conn.execute("""
    SELECT notify_no, notify_no_short, prov_name
    FROM tenders
    WHERE notify_no_short = 'IB2600264462'
""").fetchone()

if row3:
    vl_notify_no = row3[0]
    print(f"  notify_no Vĩnh Long : {vl_notify_no}")
    
    same = conn.execute("""
        SELECT notify_no_short, prov_name 
        FROM tenders WHERE notify_no = ?
    """, (vl_notify_no,)).fetchall()
    
    print(f"  Tất cả gói cùng notify_no này:")
    for s in same:
        print(f"    IB: {s[0]}  Tinh: {s[1]}")
else:
    print("  Không tìm thấy gói Vĩnh Long trong DB")

conn.close()
print()
print("XONG — paste kết quả trên vào chat")
