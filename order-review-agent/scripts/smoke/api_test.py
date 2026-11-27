"""API 验收：health / checklist（原始与解析）/ upload / materials / task checklist / 状态留痕。"""
import os

import httpx

BASE = "http://127.0.0.1:2024"
# 素材目录只给本地验收脚本用，必须由调用方显式指定，代码里不写死任何默认路径。
# 运行时链路（src/）不读该目录；程序唯一附件来源是前端对话框上传 → POST /perception/upload。
ATT = os.getenv("ORDER_REVIEW_SAMPLES")
if not ATT:
    raise SystemExit("本地验收需显式设置 ORDER_REVIEW_SAMPLES=<素材目录>；运行时程序不读该目录")


def head(t):
    print(f"\n=== {t} ===")


with httpx.Client(base_url=BASE, timeout=30) as c:
    head("1. 模板原始行（后台配置视角）")
    r = c.get("/perception/checklist").json()
    print(f"版本 {r['version']} status={r['meta']['status']} mode={r['mode']} 行数={r['count']}")
    for it in r["items"]:
        print(f"  {it['item']:<14}{it['label']:<12}{it['product']:<8}"
              f"必传={it['required']} min={it['min_count']} 触发={it['trigger_tags']}")

    head("2. 按场景解析（订单融资 → 物流单升为固定必传）")
    r = c.get("/perception/checklist", params={"product": "订单融资"}).json()
    for it in r["items"]:
        if it["item"] in ("logistics", "customs"):
            print(f"  {it['item']:<12}适用={it['applicable']} {it['trigger_reason']}")

    head("3. 上传 9 份真实附件（应收融资口径）")
    files = [("files", (fn, open(os.path.join(ATT, fn), "rb"), "text/plain"))
             for fn in sorted(f for f in os.listdir(ATT)
                              if f.endswith(".txt") and not f.startswith("附件一_"))]
    r = c.post("/perception/upload", data={"task_id": "TASK-API-1", "uploader": "验收"},
               files=files).json()
    print(f"收到 {r['count']} 份，新增 {r['new']}，跳过 {len(r['skipped'])}")
    for it in r["items"]:
        print(f"  {it['filename'][:34]:<36}{it['status']:<6}{it['size']}B "
              f"{it['sha256'][:10]}")

    head("4. 重复上传同一批（应全部 duplicate）")
    files2 = [("files", (fn, open(os.path.join(ATT, fn), "rb"), "text/plain"))
              for fn in ["01_合同_应收账款转让合同.txt"]]
    r2 = c.post("/perception/upload", data={"task_id": "TASK-API-1"}, files=files2).json()
    print(f"新增 {r2['new']} / duplicate={r2['items'][0]['duplicate']}")

    head("5. 该任务材料列表")
    r = c.get("/perception/tasks/TASK-API-1/materials").json()
    print(f"共 {r['count']} 份")
    mid = r["items"][0]["material_id"]

    head("6. 该任务适用清单（按锁定的版本+三元组解析）")
    r = c.get("/perception/tasks/TASK-API-1/checklist").json()
    print(f"task={r['task']['task_id']} product={r['task']['product']} "
          f"tags={r['task']['tags']} ver={r['task']['checklist_version']}")
    for it in r["items"]:
        print(f"  {it['label']:<12}适用={it['applicable']} 必传={it['must_upload']} {it['trigger_reason']}")

    head("7. 状态留痕")
    r = c.get(f"/perception/materials/{mid}/log").json()
    print(f"{mid} 共 {r['count']} 条")
    for it in r["items"]:
        print(f"  {it['from_status'] or '∅':<6}→ {it['to_status']:<6}"
              f"{it['reason']}  by {it['operator']}  @ {it['changed_at']}")

    head("8. 跨境任务：conditions 触发（报关单由「未触发」升为必传）")
    names = ["01_合同_应收账款转让合同.txt", "02_发票_增值税专用发票_20261102.txt",
             "04_审批单_OA审批单.txt", "05_确权函_付款确认书.txt",
             "06_中登_中登网登记查询结果.txt", "07_征信_企业征信报告.txt"]
    files3 = [("files", (fn, open(os.path.join(ATT, fn), "rb"), "text/plain"))
              for fn in names]
    c.post("/perception/upload",
           data={"task_id": "TASK-API-2", "tags": "cross_border"}, files=files3)
    r = c.get("/perception/tasks/TASK-API-2/checklist").json()
    for it in r["items"]:
        if it["item"] in ("customs", "logistics"):
            print(f"  {it['label']:<10}适用={it['applicable']} {it['trigger_reason']}")

    head("9. 文件下载")
    r = c.get(f"/perception/files/{mid}")
    print(f"status={r.status_code} type={r.headers.get('content-type')} "
          f"len={len(r.content)} disp={r.headers.get('content-disposition')}")
