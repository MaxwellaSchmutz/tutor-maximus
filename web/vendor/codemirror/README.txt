editor.js is CodeMirror 6 (MIT) bundled from source.mjs. To rebuild, copy source.mjs to an empty folder and run:

npm i codemirror@6.0.2 @codemirror/autocomplete@6.20.4 @codemirror/commands@6.11.2 @codemirror/lang-python@6.2.1 @codemirror/language@6.13.1 @codemirror/state@6.7.6 @codemirror/theme-one-dark@6.1.3 @codemirror/view@6.44.3 esbuild@0.28.2
npx esbuild source.mjs --bundle --minify --format=iife --global-name=Editor --outfile=editor.js
