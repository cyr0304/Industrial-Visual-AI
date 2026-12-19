# IVA · 工业可视化平台

把产品的三维结构、交互动效和讲解影片放进同一个展厅。以 BV-02 球阀为例，转动模型查看整体，再展开零件、切换剖面，观察启闭过程。

[产品简介](docs/handbook/IVA_EXTERNAL_PRODUCT_BRIEF.md) · [演示影片](showcase/bv02/README.md) · [结构图集](showcase/bv02/stills) · [工作台源码](Phase3/phase3-4/src)

![BV-02 球阀概念设计的爆炸分解图](showcase/bv02/Concept-A-Exploded-1080p.png)

## 本地运行展厅

使用 Node.js 22.12 或更新的兼容版本，在仓库根目录执行以下命令。打开终端显示的本地预览地址。

~~~sh
cd BV-02/phase2/phase2-5-web/phase2-5.5/app
npm ci --ignore-scripts
npm run build
npm run preview
~~~

展厅包含 A、B、B2 三套概念设计、10 个三维文件与 15 条影片。浏览器需要支持 WebGL 2 和 H.264。模型用于说明结构，几何展开顺序不代表实际拆装步骤。

## 阅读源码

| 模块 | 入口 |
| --- | --- |
| 数字展厅 | [产品和三维界面](BV-02/phase2/phase2-5-web/phase2-5.5/app/src) · [概念资产](BV-02/phase2/phase2-5-web/phase2-5.5/app/public) |
| CAD 管线 | [STEP 解析](Phase3/cad-parser) · [转换与校验](Phase3/outputs/phase3-1-r1/tools/cad-pipeline) |
| 工作台 | [上传界面](Phase3/phase3-4/src/upload_web) · [查看器](Phase3/phase3-4/src/viewer) · [成果页](Phase3/phase3-4/src/viewer/b2-demo) |
| 质量核验 | [回归测试](Phase3/phase3-4/tests) · [任务编排](Phase3/tools/orchestrator) |

## 公开版范围

展厅可独立构建。工作台基于 IVA04-14 整理，在 Phase3/phase3-4/src/viewer 下安装依赖后可分别执行 npm run build 和 npm run build:results。发布前已验证三项前端构建，未验证整套生产流程或浏览器端全部交互。

后端代码供工程阅读。部分路径、任务标识、样例指纹已替换，依赖本地环境的工具、输入登记、运行策略、第三方 CAD、历史队列、客户数据和内部运维记录均未提供。请勿在生产环境运行归档中的运维或清理逻辑。历史测试可能需要另备授权输入。

[更多项目](https://github.com/cyr0304/Project-Portfolio)
