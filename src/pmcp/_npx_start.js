'use strict'
// Loaded into npx by `pmcp.npx_start` (NODE_OPTIONS=--require). npx was started in
// the root of the file system, where it finds no project; the server that it then
// runs gets the directory it would have had. CommonJS, for every Node that npm 7+
// supports.
const childProcess = require('child_process')

const env = process.env
const start = env.PMCP_START_DIRECTORY
const nodeOptions = env.PMCP_START_NODE_OPTIONS
// For this process only. What it starts inherits none of it, so an `npx` in a
// package's install script stays in the folder of its package.
delete env.PMCP_START_DIRECTORY
delete env.PMCP_START_NODE_OPTIONS
if (nodeOptions === undefined) delete env.NODE_OPTIONS
else env.NODE_OPTIONS = nodeOptions

const spawn = childProcess.spawn
childProcess.spawn = function (file, args, options) {
  // npm's name for the command that npx runs. Install scripts have their own.
  if (start && options && options.env && options.env.npm_lifecycle_event === 'npx') {
    options = Object.assign({}, options, {
      cwd: start,
      // npm's two names for the directory it was started in.
      env: Object.assign({}, options.env, {
        INIT_CWD: start,
        npm_config_local_prefix: start,
      }),
    })
  }
  return spawn.call(this, file, args, options)
}
