import tabs from './b2-tabs.html?raw'
import controls from './b2-controls.html?raw'
import './demo.css'
import '../src/operation-controls.css'
import './iva-design.css'
import { installExpansionRangeFocus } from '../src/range-focus'

installExpansionRangeFocus()

const byId = (id: string) => document.getElementById(id)!
const loadingFailed = () => { byId('asset-status').textContent = '成果页加载失败，请返回工作台后重试。' }
const task = location.pathname.match(/^\/tasks\/(upload-[a-f0-9]{16})\/viewer\/$/)?.[1]

if (task) {
  byId('results-view').dataset.resultsMode = 'task'
  const back = byId('workbench') as HTMLAnchorElement
  back.href = '/?task=' + task
  const engineering = byId('engineering') as HTMLAnchorElement
  engineering.href = location.pathname + '?product=' + task
  void import('./single').then(({ startUploadedResults }) => startUploadedResults(task)).catch(loadingFailed)
} else {
  byId('results-view').dataset.resultsMode = 'b2'
  byId('result-title').textContent = '看懂球阀'
  byId('result-subtitle').textContent = 'BV-02 B2 示例任务 · 三片式耳轴固定球球阀'
  byId('result-navigation').innerHTML = tabs
  byId('result-controls').innerHTML = controls
  void import('./main').catch(loadingFailed)
}
