export const labels = {
  running: '分析中', completed: '已完成', needs_input: '等待补充', failed: '分析失败',
  cancelled: '已取消', interrupted: '已中断', stopped: '已停止',
}
export const steps = { overall: '总体转化率', groups: '访客分组', decomposition: '贡献分解', report: '报告核验' }
export const stages = { planner: '规划任务范围', agent: '选择下一步操作', verifier: '审查分析报告' }
export const tools = {
  profile_dataset: '检查数据范围', calculate_conversion_rate: '计算转化率', group_by_analysis: '按访客分组',
  decompose_metrics: '分解变化贡献', profile_csv: '检查表结构', aggregate_csv: '汇总指标',
  top_share: '计算前 N 名占比', execute_python: '执行自定义计算', clarify_csv: '请求补充信息',
  inspect_tables: '读取数据字典', execute_sql: '执行只读 SQL', clarify_analysis: '确认统计口径',
  read_result_page: '分页查看查询结果', compare_rate: '核对两期比率', test_factor: '检验分组解释',
  probe_driver: '剔除重点组复查', test_dimension: '追加检验维度',
}
