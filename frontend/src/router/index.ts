import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import HandoffView from '@/views/HandoffView.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/handoff-batches', name: 'handoff', component: HandoffView },
    // 通用 /handoff 工作台入口统一重定向到专用批量移交视图。
    { path: '/handoff', redirect: '/handoff-batches' },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
