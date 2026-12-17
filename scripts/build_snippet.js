#!/usr/bin/env node
/* Сборка devtools-сниппета из общих исходников: collect_core.js + snippet_hook.js.
 * Сниппет коммитится готовым (пользователь вставляет его в консоль как есть);
 * этот скрипт — dev-утилита, не часть установки расширения (D9: без npm и сборки). */
'use strict';
const fs = require('fs');
const path = require('path');

const ext = path.join(__dirname, '..', 'extension');
const core = fs.readFileSync(path.join(ext, 'collect_core.js'), 'utf8');
const hook = fs.readFileSync(path.join(ext, 'snippet_hook.js'), 'utf8');
const header =
  '/* ============ АВТОСБОРКА: node scripts/build_snippet.js ============\n' +
  ' *  Вставить целиком в консоль DevTools на открытой странице каталога WB.\n' +
  ' *  Дальше: листать каталог (или «показать ещё»), затем вызвать __dumpProducts().\n' +
   ' *  JSON копируется в буфер обмена автоматически. ============ */\n\n';
fs.writeFileSync(path.join(ext, 'devtools-snippet.js'), header + core + '\n' + hook);
console.log('extension/devtools-snippet.js собран:', fs.statSync(path.join(ext, 'devtools-snippet.js')).size, 'байт');
