// From viewer/: npm ci then node parity/build.cjs. The server ships the generated offline bundle.
const fs=require('node:fs'),path=require('node:path'),es=require('esbuild');
es.buildSync({entryPoints:[path.join(__dirname,'extract.ts')],outfile:path.join(__dirname,'extract.cjs'),nodePaths:[path.resolve(path.dirname(require.resolve('three')),'../..')],platform:'node',target:'node20',format:'cjs',bundle:true,minify:true,legalComments:'eof'});
