import { filenames, manifestSummary } from 'reknit/manifests'

const ignored = new Set(['node_modules', 'vendor', '.venv', 'venv', 'dist', 'build'])
const npmScopes = {dependencies: 'runtime', devDependencies: 'development',
  optionalDependencies: 'optional', peerDependencies: 'peer'}
const npmName = /^(?:@[a-z0-9._-]+\/)?[a-z0-9._-]+$/i
const npmRange = /^[0-9a-z.*~^<>= |+-]{1,120}$/i

export function isManifest(path) {
  const parts = path.split('/')
  const name = parts.pop()
  return !parts.some(part => ignored.has(part)) && (name === 'package.json' || filenames.includes(name))
}

function npmRows(file, contents) {
  const manifest = JSON.parse(contents.replace(/^\uFEFF/, ''))
  if (!manifest || Array.isArray(manifest) || typeof manifest !== 'object') throw new Error('Invalid manifest')
  return Object.entries(npmScopes).flatMap(([field, scope]) => {
    const dependencies = manifest[field]
    if (!dependencies || Array.isArray(dependencies) || typeof dependencies !== 'object') return []
    return Object.entries(dependencies).flatMap(([name, range]) => {
      if (!npmName.test(name) || name.length > 214 || typeof range !== 'string') return []
      // Source references can contain credentials. Only show ordinary ranges and tags.
      const shown = npmRange.test(range) ? range : range.startsWith('workspace:') ?
        'Workspace reference' : 'Source reference'
      return [{name, range: shown, file, scope, ecosystem: 'npm', conditional: false}]
    })
  })
}

export function repositorySummary(files) {
  const rows = []
  const warnings = []
  for (const [file, contents] of Object.entries(files)) {
    const name = file.split('/').at(-1)
    if (name === 'package.json') {
      try {
        rows.push(...npmRows(file, contents))
      } catch {
        warnings.push(file + ' could not be parsed.')
      }
    } else {
      const parsed = manifestSummary({[name]: contents})
      rows.push(...parsed.rows.map(row => ({...row, file, ecosystem: 'Python'})))
      warnings.push(...parsed.warnings.map(warning => file + warning.slice(name.length)))
    }
  }
  return {files: Object.keys(files), rows, warnings}
}
