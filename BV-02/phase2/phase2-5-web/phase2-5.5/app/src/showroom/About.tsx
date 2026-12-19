import { scope } from './catalog'
import { Link } from './router'
import { PageHead, Glyph } from './ui'
export default function About(){
  return <>
    <PageHead eyebrow="BV-02 / 项目档案" title="关于数字展厅">工业产品概念可视化与自动化展示项目。</PageHead>
    <div className="shell content-section compact about-grid">
      <article><p className="eyebrow">01 / 展示范围</p><h2>一套展厅，三套装配</h2><p>Concept A 和 Concept B 展示同一浮动球设计路线的尺寸变化。Concept B2 用三片式阀体、耳轴支承和蜗轮蜗杆验证不同结构的视觉表达。这里汇集三套冻结设计、已签收的正式成片及交互模型。</p><Link className="inline-link" href="/products">浏览产品 <Glyph kind="arrow"/></Link></article>
      <article><p className="eyebrow">02 / 资料追溯</p><h2>以冻结资产为依据</h2><p>产品结构和建模数据来自实建规范、冻结配置和零件清单。展厅的 15 条中文版影片基于冻结制作素材重新合成，沿用原镜头和动作。</p><Link className="inline-link" href="/media">前往视频中心 <Glyph kind="arrow"/></Link></article>
      <article><p className="eyebrow">03 / 验证边界</p><h2>用于理解设计</h2><p>{scope} 本项目不是制造商官网。承压、密封、流量、制造公差和行业认证尚未验证，三维运动与剖视用于说明装配和传动。</p></article>
    </div>
  </>
}

