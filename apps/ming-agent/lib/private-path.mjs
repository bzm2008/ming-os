import { isAbsolute, relative, sep } from 'node:path';

export function isPrivateDirectory(info, platform = process.platform) {
  if (!info?.isDirectory() || info.isSymbolicLink?.()) return false;
  if (platform === 'win32') return true;
  return info.uid === process.getuid() && !(info.mode & 0o077);
}

export function isPrivateFile(info, {platform = process.platform, singleLink = false} = {}) {
  if (!info?.isFile() || (singleLink && info.nlink !== 1)) return false;
  if (platform === 'win32') return true;
  return info.uid === process.getuid() && !(info.mode & 0o077);
}

export function isWithinDirectory(directory, path) {
  if (!isAbsolute(directory) || !isAbsolute(path)) return false;
  const rel = relative(directory, path);
  return rel === '' || (rel !== '..' && !rel.startsWith(`..${sep}`));
}
