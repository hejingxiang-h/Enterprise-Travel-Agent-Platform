<script setup lang="ts">
// 静态样例仅用于验证布局，后续业务统计应由正式 API 提供。
const metrics = [
  { label: '差旅申请', value: 24, description: '申请记录总数' },
  { label: '待审批', value: 6, description: '等待人工处理' },
  { label: 'Agent 任务', value: 12, description: '已创建的任务' },
]
const tasks = [
  {
    id: 'DEMO-003',
    title: '上海差旅方案规划',
    status: '已完成',
    tone: 'success',
  },
  {
    id: 'DEMO-002',
    title: '杭州行程政策核对',
    status: '待确认',
    tone: 'warning',
  },
  { id: 'DEMO-001', title: '北京机票报价比较', status: '待处理', tone: 'info' },
] as const
</script>

<template>
  <div class="dashboard">
    <header class="page-heading">
      <div>
        <h1>企业差旅智能平台</h1>
        <p>查看差旅申请、审批和 Agent 任务概览。</p>
      </div>
      <el-tag effect="plain" type="info">演示数据</el-tag>
    </header>

    <section class="metrics" aria-label="演示统计">
      <article
        v-for="metric in metrics"
        :key="metric.label"
        class="metric-card"
      >
        <h2>{{ metric.label }}</h2>
        <strong>{{ metric.value }}</strong>
        <p>{{ metric.description }}</p>
      </article>
    </section>

    <section class="task-panel" aria-labelledby="tasks-title">
      <header class="panel-heading">
        <h2 id="tasks-title">最近任务</h2>
      </header>
      <el-table :data="tasks" aria-label="最近任务演示列表">
        <el-table-column prop="title" label="任务名称" min-width="200" />
        <el-table-column prop="id" label="任务编号" min-width="110" />
        <el-table-column label="状态" min-width="110">
          <template #default="{ row }">
            <el-tag :type="row.tone" effect="light">{{ row.status }}</el-tag>
          </template>
        </el-table-column>
      </el-table>
    </section>
  </div>
</template>
