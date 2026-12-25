import { parse } from 'smol-toml'

export const filenames = ['pyproject.toml', 'requirements.txt', 'requirements-dev.txt', 'constraints.txt']
export const maxBytes = 65536
const allowedNames = new Set(filenames)
const requirementPattern = /^([a-z0-9][a-z0-9._-]*)(?:\[[a-z0-9_., -]+\])?\s*([<>=!~][a-z0-9.*+!<>=~, _-]*)?(?:\s*;[^\r\n]*)?$/i

export function manifestSummary(files) {
  const rows = []
  const warnings = []
  for (const filename of filenames) {
    const source = files[filename]
    if (typeof source !== 'string') continue
    let declarations
    try {
      if (filename === 'pyproject.toml') {
        const project = parse(source).project || {}
        declarations = [
          ...(Array.isArray(project.dependencies) ? project.dependencies.map(value => [value, 'runtime']) : []),
          ...Object.values(project['optional-dependencies'] || {}).flatMap(values =>
            Array.isArray(values) ? values.map(value => [value, 'optional']) : []),
        ]
        if (!declarations.length) warnings.push(filename + ' contains no supported PEP 621 declarations.')
      } else {
        declarations = source.split(/\r?\n/).map(line => line.replace(/\s+#.*$/, '').trim())
          .filter(line => line && !line.startsWith('#'))
          .map(line => [line, filename === 'constraints.txt' ? 'constraint' :
            filename === 'requirements-dev.txt' ? 'development' : 'runtime'])
      }
    } catch {
      warnings.push(filename + ' could not be parsed.')
      continue
    }
    let skipped = 0
    for (const [value, scope] of declarations) {
      const match = typeof value === 'string' && requirementPattern.exec(value.trim())
      if (!match || match[1].length > 100 || (match[2] || '').length > 100) {
        skipped++
        continue
      }
      const name = match[1].toLowerCase().replace(/[-_.]+/g, '-')
      rows.push({name, range: (match[2] || '').replace(/\s/g, ''), file: filename,
        scope, conditional: value.includes(';')})
    }
    if (skipped) warnings.push(filename + ': ' + skipped + ' unsupported entries skipped.')
  }
  return {files: Object.keys(files).filter(filename => allowedNames.has(filename)), rows, warnings}
}

export function exactPinConflicts(rows) {
  const runtime = new Map()
  for (const row of rows) {
    if (!row.conditional && row.scope === 'runtime' && !runtime.has(row.name)) {
      runtime.set(row.name, new Set())
    }
  }
  for (const row of rows) {
    if (row.conditional || !['runtime', 'constraint'].includes(row.scope) ||
        !/^==[a-z0-9][a-z0-9.+!-]*$/i.test(row.range)) continue
    runtime.get(row.name)?.add(row.range.slice(2))
  }
  return [...runtime].filter(([, pins]) => pins.size > 1)
    .map(([name, pins]) => ({name, pins: [...pins]}))
}

export function decodeInventory(value) {
  const data = JSON.parse(value)
  if (!Array.isArray(data.rows) || data.rows.length > 1000 || !Array.isArray(data.files) ||
      !data.files.every(file => allowedNames.has(file))) throw new Error('Invalid dependency inventory.')
  const rows = data.rows.map(row => {
    if (!row || !allowedNames.has(row.file) || !/^[a-z0-9][a-z0-9-]{0,99}$/.test(row.name) ||
        typeof row.range !== 'string' || !/^[a-z0-9.*+!<>=~,_-]{0,100}$/i.test(row.range) ||
        !['runtime', 'optional', 'development', 'constraint'].includes(row.scope) ||
        typeof row.conditional !== 'boolean') throw new Error('Invalid dependency entry.')
    return row
  })
  const warnings = Array.isArray(data.warnings) ? data.warnings.filter(
    warning => typeof warning === 'string' && warning.length <= 160).slice(0, 12) : []
  return {rows, files: data.files, warnings}
}
