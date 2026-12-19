export const products = [
  {
    slug: 'concept-a', id: 'BV02-A', label: 'Concept A', number: '01', key: 'a',
    name: '基础浮动球球阀', family: '浮动球系列', structure: '一体阀体 · 浮动球概念', drive: '手动杠杆直驱', parts: 21, bom: 21,
    pitch: '从一体阀体到直驱球芯，完整呈现基础球阀的装配关系。',
    intro: '阀体集成两端法兰，以独立顶盖封合。红色杠杆经阀杆直接带动球芯，用四分之一转切换开闭状态。',
    radius: '0.270 BU', length: '3.440 BU', holes: '8 个', ratio: '直接联动 · 90°',
    source: 'A/B 实建规范、Concept A 冻结参数、正式 A/B 同尺度测量报告',
    details: [['阀体与端法兰','两端法兰与阀体为一体，每端 8 个孔。'],['螺栓连接顶盖','独立顶盖由 8 个简化螺钉连接，接合面有环形垫片。'],['球芯与双侧阀座','球芯有通孔和驱动槽。两侧阀座具有球面接触区域；模型未模拟受压后的球芯位移。'],['阀杆与手动杠杆','顶部键接手柄，底部扁榫进入球芯槽，手柄直接带动球芯转动。']],
  },
  {
    slug: 'concept-b', id: 'BV02-B', label: 'Concept B', number: '02', key: 'b',
    name: '同系列尺寸变体球阀', family: '浮动球系列', structure: '一体阀体 · 浮动球概念', drive: '手动杠杆直驱', parts: 21, bom: 21,
    pitch: '沿用同一结构，改用更大的模型通径、端面距和六孔法兰。',
    intro: '保留 Concept A 的浮动球构型、独立顶盖与杠杆直驱。独立参数定义了更长的端面距、更大的通径半径和每端六孔法兰。',
    radius: '0.320 BU', length: '4.314 BU', holes: '6 个', ratio: '直接联动 · 90°',
    source: 'A/B 实建规范、Concept B 冻结参数、正式 A/B 同尺度测量报告',
    details: [['一体阀体与六孔法兰','与 A 共用设计路线；端面与孔阵列使用 B 的独立参数。'],['螺栓连接顶盖','独立顶盖与一体阀体连接，环形垫片位于接合面。'],['球芯与双侧阀座','保留通孔球芯与两侧球面贴合座圈；部件互换性未验证。'],['阀杆与手动杠杆','手柄经顶部键和阀杆底部扁榫直接驱动球芯。']],
  },
  {
    slug: 'concept-b2', id: 'BV02-B2', label: 'Concept B2', number: '03', key: 'b2',
    name: '三片式耳轴固定球球阀', family: '耳轴固定球系列', structure: '三片式阀体 · 上下耳轴', drive: '手轮经蜗轮蜗杆传动', parts: 66, bom: 29,
    pitch: '三片式阀体、双侧弹簧阀座与蜗轮传动，拆开即可看清。',
    intro: '中央阀体由两端连接体夹合。上下耳轴支承球芯，双侧弹簧推动阀座载体；侧置手轮经蜗轮蜗杆把输入传给球芯。',
    radius: '0.430 BU', length: '4.800 BU', holes: '8 个', ratio: '16∶1（动画演示）',
    source: 'B2 设计规范、参数定义及可执行配置、装配与运动验证报告',
    details: [['三片式阀体','中央阀体、左端体、右端体以通长紧固件联接，接合面分别配置环形垫片。'],['上下耳轴与球芯','上下轴颈进入独立支承套，键榫连接有通孔的球芯。'],['双侧弹簧阀座','每侧配置 8 件弹簧，沿流道方向推向载体；仅表达名义接触和预紧方向。'],['手轮、蜗杆与蜗轮','手轮固定在输入轴，蜗轮输出经阀杆和键连接球芯。模型演示手轮四圈对应球芯 90°。']],
  },
] as const

export type Product = typeof products[number]
export const bySlug = (slug: string) => products.find(product => product.slug === slug)
export const scope = '本展厅展示概念设计与视觉生产成果。建模尺寸不等同于实物规格，模型不代表生产图纸或认证结果，不可用于制造或采购决策。'
export const missing = ['材料牌号', '公称压力', '密封等级', '流量系数', '制造公差', '产品型号认证']
export const picture = (p: Product, type = 'hero') => '/images/' + p.key + '-' + type + '.webp'
export const productHref = (p: Product, viewer = false) => '/products/' + p.slug + (viewer ? '?view=3d#viewer' : '')
export const showcase = (p: Product) => p.key + '-showcase'

