import { labels, stages, steps, tools } from './labels.js'

// 把后端事件翻译成界面文案。返回空串表示该事件不生成日志行。
export function describe(kind, data) {
  const name = tools[data.name] || '工具'
  switch (kind) {
    case 'run.started': return '开始分析'
    case 'session.loaded': return data.history_pairs ? '载入最近 ' + data.history_pairs + ' 轮成功问答' : ''
    case 'run.resuming': return data.supplement ? '已收到补充说明' : '请求恢复执行'
    case 'plan.retry': return '重新确认任务范围'
    case 'verification.retry': return '重新审查证据'
    case 'checkpoint.resumed': return '从检查点继续'
    case 'checkpoint.replayed': return '读取已保存的结果'
    case 'turn.started': return stages[data.stage]
    case 'tool.started': return name
    case 'tool.succeeded': return name + ' · ' + data.summary
    case 'tool.failed': return name + '未完成 · ' + data.summary
    case 'tool.reused': return '复用已有计算 · ' + name
    case 'plan.created': return '生成分析计划'
    case 'knowledge.retrieved': return '检索业务口径 · ' + data.sources.join('、')
    case 'plan.revised': return ({
      reversal: '发现趋势反转，增加贡献分解',
      price_drop: '客单价下降，检查商品品类',
      both_drop: '订单量和客单价均下降，核对品类、买家和地区',
      volume_drop: '订单量下降，检查买家构成和地区分布',
      rate_confirmed: '已核实比率变化方向，检查样本构成和组内比率',
      rate_offset: '地区构成和组内变化方向相反，改按订单件数交叉核对',
      probe_driver: '剔除同向贡献最大的组，重新查询两期比率',
      test_dimension: '证据不足，追加检验另一个候选维度',
      offset: '订单量与客单价变动方向相反，增加交叉核对',
      concentration: '重点品类降幅达到全站净降幅的一半，核对销量和件均金额',
    })[data.code] || '更新计划，补查遗漏指标'
    case 'verification.failed': return '核验未通过 · ' + data.code
    case 'verification.passed': {
      if (data.code === 'exploratory') return '含未经独立复算的探索结果'
      const notes = (data.checks || []).filter(c => c.level === 'not_available')
      return notes.length ? '报告核验通过（' + notes.length + ' 项未独立核验）' : '报告核验通过'
    }
    case 'evidence.invalidated': return '统计范围变化，重新取证'
    case 'evidence.reused': return '复用已有证据'
    case 'model.failed': return '模型调用失败'
    default: return kind.startsWith('run.') ? labels[kind.slice(4)] : ''
  }
}
