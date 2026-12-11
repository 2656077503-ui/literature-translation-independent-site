const services = {
  'zh-en': {
    title: '中文译英文'
  },
  'en-zh-figures': {
    title: '英文译中文'
  }
};

const apiBase = (window.TRANSLATION_API_BASE || '').replace(/\/$/, '');
const codePattern = /^LIT-P-[0-9a-f]{32}$/;

const select = document.querySelector('#service-select');
const fileInput = document.querySelector('#paper-file');
const fileResult = document.querySelector('#file-result');
const codeInput = document.querySelector('#pickup-code');
const generateButton = document.querySelector('#generate-result');
const resultsStatus = document.querySelector('#results-status');
const downloadLink = document.querySelector('#download-result');
let validFile = null;
let apiReady = false;
let maxFileBytes = 5 * 1024 * 1024;
let outputUrl = null;

function clearResult() {
  if (outputUrl) URL.revokeObjectURL(outputUrl);
  outputUrl = null;
  downloadLink.hidden = true;
  downloadLink.removeAttribute('href');
}

function updateReady() {
  const validCode = codePattern.test(codeInput.value.trim());
  generateButton.disabled = !validFile || !apiReady || !validCode;
  if (!apiBase) resultsStatus.textContent = '独立翻译接口尚未接通，暂不能提交文件。';
  else if (!apiReady) resultsStatus.textContent = '翻译服务暂未就绪，请稍后再试。';
  else if (!codeInput.value.trim()) resultsStatus.textContent = '请填写独立领取码。';
  else if (!validCode) resultsStatus.textContent = '领取码格式不正确；本站使用 LIT-P- 开头的独立码。';
  else if (!validFile) resultsStatus.textContent = '请先选择并检查文件。';
  else resultsStatus.textContent = '材料已就绪，可以生成结果。';
}

function resetForServiceChange() {
  clearResult();
  updateReady();
}

select.addEventListener('change', resetForServiceChange);
fileInput.addEventListener('change', () => {
  validFile = null;
  clearResult();
  fileResult.textContent = '';
  fileResult.classList.remove('error');
  updateReady();
});
codeInput.addEventListener('input', () => {clearResult(); updateReady();});
updateReady();

if (apiBase) fetch(`${apiBase}/api/health`, {cache: 'no-store'})
  .then(response => response.ok ? response.json() : null)
  .then(data => {
    apiReady = Boolean(data?.ready);
    if (Number.isFinite(data?.max_file_bytes)) maxFileBytes = data.max_file_bytes;
    document.querySelector('#upload-limits').textContent =
      `仅支持可选中、可复制文字的 PDF，最多 ${data?.max_pages || 20} 页、${Math.floor(maxFileBytes / 1024 / 1024)} MB。扫描版 PDF、Word 和图片暂不支持；无法识别的材料会提示转人工。`;
    updateReady();
  })
  .catch(() => { apiReady = false; updateReady(); });

document.querySelector('#check-file').addEventListener('click', async () => {
  validFile = null;
  clearResult();
  fileResult.classList.remove('error');
  const file = fileInput.files?.[0];
  if (!file) {
    fileResult.textContent = '请先选择一个文件。';
    fileResult.classList.add('error');
  } else if (file.size > maxFileBytes) {
    fileResult.textContent = `文件超过 ${Math.floor(maxFileBytes / 1024 / 1024)} MB，请选择较小的文件。`;
    fileResult.classList.add('error');
  } else {
    const suffix = file.name.toLowerCase().split('.').pop();
    if (suffix !== 'pdf') {
      fileResult.textContent = '目前仅支持可提取文字的 PDF。请勿上传 Word 或图片。';
      fileResult.classList.add('error');
    } else {
      validFile = file;
      fileResult.textContent = `已选择：${file.name}（${(file.size / 1024 / 1024).toFixed(2)} MB）。`;
      document.querySelector('#results').scrollIntoView({behavior: 'smooth'});
    }
  }
  updateReady();
});

async function pdfFromResponse(response) {
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || `生成失败（HTTP ${response.status}）。`);
  }
  const blob = await response.blob();
  if (blob.type !== 'application/pdf' || blob.size < 100) throw new Error('服务器没有返回有效 PDF。');
  return {blob, remaining: response.headers.get('X-Translation-Remaining')};
}

async function waitForResult(jobId, code) {
  const deadline = Date.now() + 16 * 60 * 1000;
  while (Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, 3000));
    const response = await fetch(`${apiBase}/api/jobs/${encodeURIComponent(jobId)}`, {
      headers: {'X-Pickup-Code': code}, cache: 'no-store'
    });
    if (response.status === 202) continue;
    return pdfFromResponse(response);
  }
  throw new Error('处理时间较长，请稍后用同一服务码和文件重试；已保存结果不会重复扣次。');
}

generateButton.addEventListener('click', async () => {
  if (!validFile || !apiReady || !codePattern.test(codeInput.value.trim())) return;
  generateButton.disabled = true;
  resultsStatus.textContent = '正在翻译并生成 PDF，请保持页面打开……';
  clearResult();
  try {
    const code = codeInput.value.trim();
    const response = await fetch(`${apiBase}/api/generate?service=${encodeURIComponent(select.value)}`, {
      method: 'POST',
      headers: {'Content-Type': 'application/octet-stream',
                'X-Upload-Filename': encodeURIComponent(validFile.name),
                'X-Pickup-Code': code},
      body: validFile
    });
    let result;
    if (response.status === 202) {
      const job = await response.json();
      if (!job.job_id) throw new Error('服务器没有返回任务编号，请稍后重试。');
      result = await waitForResult(job.job_id, code);
    } else {
      result = await pdfFromResponse(response);
    }
    const {blob, remaining} = result;
    outputUrl = URL.createObjectURL(blob);
    downloadLink.href = outputUrl;
    downloadLink.download = `文献翻译_${services[select.value].title}.pdf`;
    downloadLink.hidden = false;
    const balance = remaining === 'unlimited' ? '，本码不限次' :
      remaining === null ? '' : `，本码剩余 ${remaining} 次`;
    resultsStatus.textContent = `结果已生成${balance}。点击下方链接下载，并对照原稿核对译文。`;
  } catch (error) {
    resultsStatus.textContent = error.message || '生成失败，请稍后重试。';
  } finally {
    generateButton.disabled = false;
  }
});

window.addEventListener('beforeunload', clearResult);
