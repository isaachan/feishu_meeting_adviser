const scenarios = [
  {
    label: '场景 01 · 评审会',
    steps: [
      ['大家准备敲定发布时间', '讨论已经来到发布时间，但灰度策略还没有被确认。'],
      ['会参谋结合会议材料', '议程附带的发布计划写了回滚方案，却没有写清首批用户范围。'],
      ['飞书私聊收到建议', '建议先确认首批灰度用户和放量条件，再决定具体发布时间。'],
    ],
  },
  {
    label: '场景 02 · 授权订阅',
    steps: [
      ['参会者通过飞书提交申请', '参会者私聊会参谋，申请订阅本场会议的回答。'],
      ['会话发起人收到审批卡片', '会话发起人在飞书私聊中同意或拒绝这次申请。'],
      ['批准后，参会者收到后续回答', '订阅从批准后生效，不补发历史回答，也不提供完整字幕或录音。'],
    ],
  },
];

const byId = (id) => document.getElementById(id);
const demoButtons = [...document.querySelectorAll('[data-demo]')];
const next = byId('scene-next');
const formatStep = (n) => String(n).padStart(2, '0');
let sceneIndex = 0;
let stepIndex = 0;

function renderDemo() {
  const { label, steps } = scenarios[sceneIndex];
  const [title, body] = steps[stepIndex];
  byId('scene-label').textContent = label;
  byId('scene-title').textContent = title;
  byId('scene-body').textContent = body;
  byId('scene-count').textContent = `${formatStep(stepIndex + 1)} / ${formatStep(steps.length)}`;
  next.textContent = stepIndex === steps.length - 1 ? '重新演示 ↻' : '下一步 →';
  demoButtons.forEach((button) => {
    button.setAttribute('aria-pressed', String(Number(button.dataset.demo) === sceneIndex));
  });
}

demoButtons.forEach((button) => button.addEventListener('click', () => {
  sceneIndex = Number(button.dataset.demo);
  stepIndex = 0;
  renderDemo();
}));

next.addEventListener('click', () => {
  stepIndex = (stepIndex + 1) % scenarios[sceneIndex].steps.length;
  renderDemo();
});

const statFields = [
  ['meetings', 'stat-meetings'],
  ['minutes', 'stat-minutes'],
  ['suggestions', 'stat-suggestions'],
];
const RELEASE_PAGE = 'https://github.com/isaachan/meetingadvisor-client/releases/latest';
const RELEASE_ASSET_PREFIX = 'https://github.com/isaachan/meetingadvisor-client/releases/download/';
const releaseTargets = [
  ['macos-arm64', 'download-macos', 'macos-release'],
  ['windows-x64', 'download-windows', 'windows-release'],
];

function renderAsOf(id, generatedAt) {
  const generated = new Date(generatedAt);
  if (Number.isNaN(generated.getTime())) return;
  const label = new Intl.DateTimeFormat('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
  }).format(generated);
  byId(id).textContent = `数据截至 ${label}`;
}

function renderStats(data) {
  if (data.schema !== 1) return false;
  const valid = statFields.every(([key]) => Number.isInteger(data[key]) && data[key] >= 0);
  if (!valid || typeof data.generated_at !== 'string') return false;
  statFields.forEach(([key, id]) => {
    byId(id).textContent = new Intl.NumberFormat('zh-CN').format(data[key]);
  });
  renderAsOf('stats-as-of', data.generated_at);
  return true;
}

async function loadStats() {
  try {
    const response = await fetch('./stats/stats.json', { cache: 'no-store' });
    if (!response.ok) return;
    renderStats(await response.json());
  } catch {
    // Keep the em dashes and the "暂未公开" label.
  }
}

function renderRelease(data) {
  const release = data.release;
  if (!release || typeof release !== 'object' || Array.isArray(release)) return false;
  if (typeof release.version !== 'string' || !/^\d+\.\d+\.\d+$/.test(release.version)) return false;
  if (!release.assets || typeof release.assets !== 'object' || Array.isArray(release.assets)) return false;
  releaseTargets.forEach(([key, linkId, statusId]) => {
    const link = byId(linkId);
    const status = byId(statusId);
    const asset = release.assets[key];
    if (asset && typeof asset.url === 'string' && asset.url.startsWith(RELEASE_ASSET_PREFIX)) {
      link.href = asset.url;
      status.textContent = `最新版 v${release.version}`;
    } else {
      link.href = RELEASE_PAGE;
      status.textContent = '暂不可用，前往 GitHub 查看';
    }
  });
  return true;
}

function renderDownloads(data) {
  if (data.schema !== 1) return false;
  if (!Number.isInteger(data.downloads) || data.downloads < 0) return false;
  if (typeof data.generated_at !== 'string') return false;
  byId('stat-downloads').textContent = new Intl.NumberFormat('zh-CN').format(data.downloads);
  renderAsOf('downloads-as-of', data.generated_at);
  return true;
}

async function loadDownloads() {
  try {
    const response = await fetch('./stats/downloads.json', { cache: 'no-store' });
    if (!response.ok) return;
    const data = await response.json();
    renderDownloads(data);
    renderRelease(data);
  } catch {
    // Keep the em dash and the "暂未公开" label.
  }
}

loadStats();
loadDownloads();

const navLinks = [...document.querySelectorAll('.navlinks a')];
const navSections = navLinks.map((link) => byId(link.hash.slice(1)));
const header = document.querySelector('.top');
const download = byId('download');

function syncNav() {
  const marker = header.getBoundingClientRect().bottom + 32;
  const active = download.getBoundingClientRect().top > marker
    ? navSections.findLastIndex((section) => section.getBoundingClientRect().top <= marker)
    : -1;
  navLinks.forEach((link, index) => {
    if (index === active) link.setAttribute('aria-current', 'location');
    else link.removeAttribute('aria-current');
  });
}

window.addEventListener('scroll', syncNav, { passive: true });
window.addEventListener('resize', syncNav);
syncNav();
