import { Link } from './router'
import { PageHead } from './ui'
export default function NotFound(){
  return <><PageHead eyebrow="BV-02 / 导航提示" title="未找到此页面">该地址没有对应的展品或栏目。</PageHead>
    <div className="shell content-section compact action-row"><Link className="action primary" href="/">返回首页</Link><Link className="action outline" href="/products">查看产品目录</Link></div></>
}

