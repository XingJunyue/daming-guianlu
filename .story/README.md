# 增量账本同步工作流（Incremental Ledger Workflow）

为避免云端写作会话直接读写超长文件（`追踪/_tracking-state.json` 已逾 120 KB、`写作交接.md` 已逾 60 KB）导致截断或双账本漂移，本仓库采用 **单章增量 Delta + 零依赖本地同步脚本** 机制。

## 1. 云端会话写完新章后的步骤

1. 将正文写入 `正文/第NNN章_<章名>.md`（不修改已有旧章正文）。
2. 在 `.story/pending/` 下新增一个不超过 5 KB 的单章增量文件：`.story/pending/第NNN章.json`（格式见 `.story/delta-schema.json`）。
3. **不要直接编辑** `追踪/_tracking-state.json`、`追踪/` 下派生 Markdown 或 `写作交接.md`。

## 2. 本地或 CI 合并与校验

```bash
# 仅做只读一致性校验（正文 / _tracking-state.json / 逐章记录 / wordcount_records / 写作交接.md）
python3 scripts/ledger_sync.py validate

# 演练合并（不改写磁盘文件，验证 schema、字数校验和与合并后一致性）
python3 scripts/ledger_sync.py sync --dry-run

# 正式合并所有 .story/pending/第NNN章.json 并归档至 .story/archive/
python3 scripts/ledger_sync.py sync

# 仅从 追踪/_tracking-state.json 重新渲染 追踪/ 派生视图
python3 scripts/ledger_sync.py render
```

## 3. 单章 Delta 示例（`.story/pending/第093章.json`）

```json
{
  "delta_version": 1,
  "chapter": 93,
  "title": "弃车保帅，夹墙起银",
  "story_time": "景宁七年十一月初九日申时初",
  "scene": "南京守备府内库偏殿",
  "summary": "高禄当堂嫁祸高福，苏珩率南京锦衣卫直扑守备府内库偏殿夹墙，抢在死士纵火前起出二十四万两真盐银与分赃真账册。",
  "next_chapter_commitment": "第94章清点真银真账，三司大堂终审定谳并在初十子时前解除十日死限。",
  "handover_row": {
    "facts": "十一月初九日申时初，高禄当堂嫁祸高福；苏珩率锦衣卫直扑守备府内库偏殿夹墙起出二十四万两真盐银与真账册。",
    "knowledge_boundary": "真银真账人赃俱获；高禄断尾彻底破产。",
    "foreshadow_hooks": "F014将于第95章回收；F015京城靠山与徽州线待续。"
  },
  "character_updates": {
    "苏珩": {
      "role_tier": "核心",
      "change_note": "识破高禄断尾后手，亲率锦衣卫于内库偏殿夹墙起出二十四万两真盐银与真账册",
      "location": "南京守备府内库偏殿",
      "state": "起获真银真账，胜局已定",
      "goal": "押解真银真账回三司大堂结案并在初十子时前解除十日死限"
    }
  },
  "timeline_events": [
    {
      "id": "E094",
      "story_time": "景宁七年十一月初九日申时初",
      "characters": ["苏珩", "周德海", "高禄"],
      "objective_fact": "苏珩截断高禄销赃后手，率南京锦衣卫从守备府内库偏殿夹墙起获二十四万两真盐银与分赃真账册。",
      "reader_knowledge": "读者已知真银真账已完好起获，高禄彻底无路可退。",
      "reveal_status": "已揭示",
      "reveal_chapter": 93
    }
  ],
  "foreshadow_updates": []
}
```
