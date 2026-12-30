import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

// Synthetic host state for tests. No real DSH profile or credential is read.
export function makeFakeDshHome(t, prefix = 'zlc-fake-dsh-') {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), prefix))
  t.after(() => fs.rmSync(home, { recursive: true, force: true }))
  const secret = Buffer.alloc(32, 7).toString('base64url')
  fs.writeFileSync(path.join(home, '.credentials.yaml'), [
    'records:',
    '  client-connection/browser-session:',
    '    payload:',
    `      secret: ${secret}`,
    '',
  ].join('\n'), { mode: 0o600 })
  return home
}

export function pythonEnv(home, extra = {}) {
  return {
    ...process.env,
    DSH_HOME: home,
    HOME: home,
    USERPROFILE: home,
    PYTHONIOENCODING: 'utf-8',
    PYTHONUTF8: '1',
    ...extra,
  }
}
