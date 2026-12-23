# Delta Semantic Analysis Contract

输出文件必须是 JSON 对象，最小结构如下：

```json
{
  "schema": "frontend-delta-partial-spec/v1",
  "pair_id": "copy from chunk",
  "delta_sha256": "copy from chunk",
  "chunk_id": "copy from chunk",
  "feature_groups": [
    {
      "fg_id": "FG-<chunk>-<name>",
      "title": "功能组",
      "features": [
        {
          "fc_id": "FC-<chunk>-001",
          "title": "功能",
          "intent_status": "INFERRED",
          "confidence": 0.0,
          "critical": true,
          "observability": "OBSERVABLE",
          "delta_point_ids": ["DP-..."],
          "occurrence": {
            "event": "具体状态或握手事件",
            "signals": ["信号名"]
          },
          "semantic_checkers": [
            {
              "checker_id": "CK-<chunk>-001-I",
              "layer": "INTERNAL_PROTOCOL",
              "attempt_condition": "何时真正尝试检查",
              "pass_condition": "通过条件",
              "required_signals": ["信号名"]
            },
            {
              "checker_id": "CK-<chunk>-001-E",
              "layer": "EXTERNAL_BEHAVIOR",
              "attempt_condition": "何时真正尝试检查",
              "pass_condition": "独立的外部效果条件",
              "required_signals": ["信号名"]
            }
          ]
        }
      ]
    }
  ],
  "invariants": [
    {
      "assertion_id": "AS-<chunk>-001",
      "scope": "模块或接口",
      "attempt_condition": "断言被实际触发的条件",
      "property": "不想改变的协议约束",
      "required_signals": ["信号名"]
    }
  ],
  "unresolved_delta_point_ids": []
}
```

规则：

- chunk 的每个 point_id 必须且只能出现一次。
- 无法确定设计意图时放入 `unresolved_delta_point_ids`，不能机械归为预期功能。
- `INFERRED` 表示根据静态 RTL 高置信度推断，不等于经过人工规格确认。
- occurrence 和 checker 必须分离。
- `resetDone`、状态位或同源组合逻辑不能单独作为“功能正确”的证据。
- 外部 checker 应检查训练前后、接口事务、预测结果、恢复路径等独立效果。
- 缺少观测信号时使用 `NOT_OBSERVABLE`，不得用性能或周期数代替功能 checker。
- baseline 只能读取源码，严禁执行。
