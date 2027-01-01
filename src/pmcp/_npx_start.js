'use strict'
// Loaded into npx by `pmcp.npx_start` (NODE_OPTIONS=--require). npx was started in
// the root of the file system, where it finds no project; the server that it then
// runs gets the directory it would have had. CommonJS, for every Node that npm 7+
// supports.
const childProcess = require('child_process')
const fs = require('fs')
const path = require('path')

const env = process.env
const start = env.PMCP_START_DIRECTORY

/** Is this npm itself, and not a program that starts it? That one passes all on. */
function isNpm() {
  try {
    const program = path.basename(fs.realpathSync(process.argv[1]))
    return /^np[mx](-cli)?\.js$/.test(program)
  } catch (_) {
    return false
  }
}

/** A text as it is without the `%40` and the like of an address. */
const plain = (text) =>
  Buffer.from(String(text))
    .toString('latin1')
    .replace(/%([0-9a-f]{2})/gi, (_, hex) => String.fromCharCode(parseInt(hex, 16)))

const login = env.PMCP_START_NPM_LOGIN
// Also in a program that is not npm: what it starts could be the server.
delete env.PMCP_START_NPM_LOGIN

if (start && isNpm()) {
  const nodeOptions = env.PMCP_START_NODE_OPTIONS
  // For this process only. What it starts inherits none of it, so an `npx` in a
  // package's install script stays in the folder of its package.
  delete env.PMCP_START_DIRECTORY
  delete env.PMCP_START_NODE_OPTIONS
  if (nodeOptions === undefined) delete env.NODE_OPTIONS
  else env.NODE_OPTIONS = nodeOptions
  // Set if pmcp itself runs below an npx. npm's helpers would inherit it, and it is
  // the mark of the server below.
  delete env.npm_lifecycle_event

  const before = Object.assign({}, env)
  const secrets = []
  if (login) {
    // npm asks for a variable of its settings by its name, and gets it. A list or a
    // copy of the variables does not have it, so no process that npm starts does.
    const values = new Map(Object.entries(JSON.parse(login)))
    secrets.push(...[...values.values()].filter(Boolean).map(plain))
    process.env = new Proxy(env, {
      get: (target, name) =>
        target[name] === undefined ? values.get(name) : target[name],
      // Without this, Node refuses a new value for a variable that is set.
      set: (target, name, value) => {
        target[name] = value
        return true
      },
    })
  }

  const spawn = childProcess.spawn
  childProcess.spawn = function (file, args, options) {
    const event = options && options.env && options.env.npm_lifecycle_event
    if (secrets.length) {
      // npm passes its settings on, filled in, and its global file can name the variable
      // too. What npm itself set with a login in it is left out. Not a path: a short
      // login, such as a user's name, can be in one by chance.
      const given = Object.assign({}, (options && options.env) || process.env)
      for (const name of Object.keys(given)) {
        const text = plain(given[name])
        if (given[name] === before[name] || path.isAbsolute(text)) continue
        if (secrets.some((secret) => text.includes(secret))) delete given[name]
      }
      if (!Array.isArray(args)) [args, options] = [[], options || args]
      options = Object.assign({}, options, { env: given })
    }
    // npm's name for the command that npx runs. Install scripts have their own.
    if (event === 'npx') {
      options = Object.assign({}, options, {
        cwd: start,
        // npm's names for the directory it was started in.
        env: Object.assign({}, options.env, {
          INIT_CWD: start,
          npm_config_local_prefix: start,
          npm_package_json: path.join(start, 'package.json'),
        }),
      })
    } else if (!event && options && options.stdio === 'inherit') {
      // The server, started in a way that is not known here.
      throw new Error(
        'pmcp cannot give the server its directory with this npx. Install npm 7 or ' +
          'newer, or set "cwd" in the entry of the server.'
      )
    }
    return spawn.call(this, file, args, options)
  }
}
