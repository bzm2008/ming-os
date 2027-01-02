import { access, readFile } from 'node:fs/promises';
import { constants } from 'node:fs';
import { spawn } from 'node:child_process';

export async function usesMingSystemAccount(platform = process.platform) {
  if (platform !== 'linux') return false;
  try {
    const release = await readFile('/etc/os-release', 'utf8');
    if (!/^ID=(?:ming-os|"ming-os"|'ming-os')$/mu.test(release)) return false;
    await access('/usr/local/bin/ming-settings', constants.X_OK);
    // A desktop package can also be updated on an older image.
    await access('/usr/local/lib/ming-os/ming_sca_settings.py', constants.R_OK);
    return true;
  } catch {
    return false;
  }
}

export async function openMingAccountSettings() {
  const child = spawn('/usr/local/bin/ming-settings', ['--page', 'account'], {detached: true, stdio: 'ignore'});
  await new Promise((resolve, reject) => {
    child.once('spawn', resolve);
    child.once('error', reject);
  });
  child.unref();
}

export function watchSystemAccount(read, onChanged) {
  let previous;
  let pending;

  async function check() {
    if (pending) return pending;
    pending = (async () => {
      let status;
      try {
        status = await read();
      } catch {
        // A locked keyring or read timeout does not establish an account change.
        return undefined;
      }
      const revision = status.loggedIn ? status.revision : null;
      const wasLoggedIn = typeof previous === 'string';
      const changed = previous !== undefined && previous !== revision;
      previous = revision;
      if (changed) onChanged(status.loggedIn, wasLoggedIn);
      return status.loggedIn;
    })();
    try {
      return await pending;
    } finally {
      pending = undefined;
    }
  }

  return {check};
}
