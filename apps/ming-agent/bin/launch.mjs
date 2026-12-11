import { existsSync, mkdtempSync, writeFileSync, readFileSync, rmSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { spawn } from 'node:child_process';
import { stateDirectory } from '../lib/state.mjs';
import { modelsConfig, siliconcloudKey } from '../lib/siliconcloud.mjs';
import { desktopFailureMessage } from '../lib/desktop-errors.mjs';
import { installedPapyrusTools } from '../lib/papyrus.mjs';
import { officeAvailable, officeTools } from '../lib/office-export.mjs';

const root = fileURLToPath(new URL('..', import.meta.url));
const cli = join(root, 'node_modules', '.bin', 'pi');
const extensionPath = join(root, '.pi', 'extensions', 'ming-agent.ts');
const systemPromptPath = join(root, '.pi', 'system-prompt.md');
const expected = ['create_app', 'delete_app', 'edit_app', 'get_task_status', 'list_apps', 'list_tasks', 'preview_app', 'read', 'rerun_task', 'search_web',
  ...installedPapyrusTools(), ...(officeAvailable() ? Object.values(officeTools) : [])].sort();

function systemPrompt(tools) {
  const policy = readFileSync(systemPromptPath, 'utf8').trim();
  if (!policy) throw new Error('Ming Agent system prompt is empty.');
  return `${policy}\n\n已注册工具：${tools.join(', ')}。`;
}

async function checkExtension(agentDir) {
  const { DefaultResourceLoader, SettingsManager } = await import('@earendil-works/pi-coding-agent');
  const loader = new DefaultResourceLoader({
    cwd: agentDir, agentDir, settingsManager: SettingsManager.inMemory(),
    additionalExtensionPaths: [extensionPath], noExtensions: true, noSkills: true,
    noPromptTemplates: true, noContextFiles: true,
  });
  await loader.reload();
  const { extensions, errors } = loader.getExtensions();
  if (errors.length) throw new Error(errors.map(({ error }) => error).join('\n'));
  const extension = extensions.find(({ resolvedPath }) => resolvedPath === extensionPath);
  const actual = [...(extension?.tools.keys() ?? [])].sort();
  const denyShell = extension?.handlers.get('user_bash')?.[0];
  const refusal = (await denyShell?.())?.result;
  if (extensions.length !== 1 || JSON.stringify(actual) !== JSON.stringify(expected) ||
      refusal?.exitCode !== 126 || refusal.output !== '我无法执行命令。' || refusal.cancelled || refusal.truncated) {
    throw new Error('Ming extension must load with its restricted tool set and shell disabled.');
  }
  return actual;
}

async function prepareModel(agentDir) {
  const settings = JSON.parse(readFileSync(join(root, '.pi', 'settings.json'), 'utf8'));
  settings.defaultModel = process.env.MING_SILICONCLOUD_MODEL ?? settings.defaultModel;
  const { defaultProvider: provider, defaultModel: modelId } = settings;
  const models = modelsConfig(settings, '$SILICONFLOW_API_KEY');
  const modelsPath = join(agentDir, 'models.json');
  writeFileSync(join(agentDir, 'settings.json'), JSON.stringify(settings), { mode: 0o600 });
  writeFileSync(modelsPath, JSON.stringify(models), { mode: 0o600 });

  const { ModelRuntime } = await import('@earendil-works/pi-coding-agent');
  const runtime = await ModelRuntime.create({ modelsPath, authPath: join(agentDir, 'auth.json'), allowModelNetwork: false });
  const model = runtime.getModel(provider, modelId);
  const { baseUrl, api } = models.providers[provider];
  if (model?.provider !== provider || model.id !== modelId || model.baseUrl !== baseUrl || model.api !== api) {
    throw new Error(`Pi did not register the exact SiliconCloud model ${provider}/${modelId}.`);
  }
  return { provider, modelId };
}

async function runTerminal() {
  delete process.env.MING_AGENT_DESKTOP_SESSION;
  delete process.env.MING_AGENT_DESKTOP_RUN;
  delete process.env.MING_AGENT_DESKTOP_SOURCE;
  if (!existsSync(cli)) throw new Error('Install the pinned Pi with npm install in apps/ming-agent.');
  const args = process.argv.slice(2);
  const cliOptions = [];
  if (['-p', '--print', '--help', '--version', '-h', '-v'].includes(args[0])) cliOptions.push(args.shift());
  if (args[0] === '--') args.shift();
  const checkOnly = args.length === 1 && args[0] === '--check';
  if (!checkOnly && args.some((argument) => argument.startsWith('-'))) {
    throw new Error('Use pi [--print] "prompt", pi --check, pi --help, or pi --version.');
  }
  const informational = cliOptions.some((value) => ['--help', '--version', '-h', '-v'].includes(value));
  if (informational) {
    if (cliOptions.some((value) => ['--version', '-v'].includes(value))) {
      const path = join(root, 'node_modules/@earendil-works/pi-coding-agent/package.json');
      console.log(JSON.parse(readFileSync(path, 'utf8')).version);
      return;
    }
    const agentDir = mkdtempSync(join(tmpdir(), 'ming-agent-help-'));
    process.on('exit', () => rmSync(agentDir, { recursive: true, force: true }));
    const child = spawn(process.execPath, [cli, ...cliOptions], { stdio: 'inherit',
      env: {...process.env, PI_CODING_AGENT_DIR: agentDir} });
    await new Promise((resolve, reject) => {
      child.once('error', reject);
      child.once('exit', (code) => { process.exitCode = code ?? 1; resolve(); });
    });
    return;
  }
  const agentDir = mkdtempSync(join(stateDirectory(), 'pi-'));
  process.on('exit', () => rmSync(agentDir, { recursive: true, force: true }));
  const piEnv = { ...process.env, PI_CODING_AGENT_DIR: agentDir };
  const run = (options) => {
    const child = spawn(process.execPath, [cli, ...options], { stdio: 'inherit', env: piEnv });
    child.on('error', (error) => { console.error(error.message); process.exitCode = 1; });
    child.on('exit', (code, signal) => { process.exitCode = code ?? (signal === 'SIGINT' ? 130 : 1); });
    for (const signal of ['SIGTERM', 'SIGINT', 'SIGHUP']) process.on(signal, () => child.kill(signal));
  };
  if (checkOnly) {
    await prepareModel(agentDir);
    console.log(`Ming extension OK (${(await checkExtension(agentDir)).join(', ')}); shell disabled.`);
  } else {
    const { provider, modelId } = await prepareModel(agentDir);
    const key = siliconcloudKey();
    if (!key) {
      throw new Error('SiliconCloud key unavailable. Check Baiwork or set SILICONFLOW_API_KEY.');
    }
    const tools = await checkExtension(agentDir);
    piEnv.SILICONFLOW_API_KEY = key;
    run(['--offline', '--no-approve', '--no-extensions', '--no-mcp', '--no-skills', '--no-prompt-templates',
      '--no-context-files', '--no-builtin-tools', '--no-session', '--provider', provider,
      '--model', modelId, '--models', `${provider}/${modelId}`,
      '--system-prompt', systemPrompt(tools), '-e', extensionPath, ...cliOptions, '--', ...args]);
  }
}

try {
  if (process.argv[2] === '--desktop-worker') {
    const agentDir = mkdtempSync(join(stateDirectory(), 'pi-desktop-'));
    try {
      const { runDesktopWorker } = await import('../lib/desktop-worker.mjs');
      const hosted = process.env.MING_AGENT_HOSTED === '1';
      await runDesktopWorker({
        agentDir, hosted,
        extensionPath: hosted ? join(root, '.pi', 'extensions', 'ming-search.ts') : extensionPath,
        tools: hosted ? ['search_web'] : expected,
        systemPrompt: hosted ? () => '你是铭荼的官方托管助理。请回答主对话，必要时使用 search_web，并注明来源。' : systemPrompt,
      });
    } finally {
      rmSync(agentDir, { recursive: true, force: true });
    }
  } else {
    await runTerminal();
  }
} catch (error) {
  if (process.argv[2] === '--desktop-worker') {
    console.log(JSON.stringify({kind: 'end', status: 'failed', detail: desktopFailureMessage(error)}));
  } else console.error(error.message);
  process.exitCode = 1;
}
