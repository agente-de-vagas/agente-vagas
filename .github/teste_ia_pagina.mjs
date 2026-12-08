// Teste temporário: roda a função analisarComIA() da própria página (docs/index.html)
// com o currículo e a chave guardados nos Secrets. Imprime só um resumo, sem dados pessoais.
import { readFileSync } from "node:fs";

const html = readFileSync("docs/index.html", "utf8");
const ini = html.indexOf("  const SCHEMA = {");
const fim = html.indexOf("  // Fluxo da análise");
const modelos = html.match(/const MODELOS_GEMINI = (\[[^\]]*\]);/)[1];
if (ini < 0 || fim < 0) throw new Error("não achei o código da IA na página");

const vagas = JSON.parse(readFileSync("docs/vagas.json", "utf8")).vagas.slice().reverse();
const pdf = readFileSync(process.env.CV_PATH);
const arquivo = { arrayBuffer: async () => pdf.buffer.slice(pdf.byteOffset, pdf.byteOffset + pdf.byteLength) };

const codigo = `const MODELOS_GEMINI = ${modelos}; const MAX_VAGAS_IA = 60;\n` +
  html.slice(ini, fim).replace(/^\s*\/\/ -+\s*$/gm, "") + "\nreturn analisarComIA;";
const analisarComIA = new Function("vagas", codigo)(vagas);

const r = await analisarComIA(arquivo, process.env.GEMINI_API_KEY);
const validas = (r.vagas || []).filter((v) => Number.isInteger(v.indice) && v.indice < vagas.length && v.motivo);
const campos = ["nivel", "anos_experiencia", "area", "experiencias", "o_que_procura"].filter((c) => r[c] !== undefined);
console.log(`RESULTADO: ${validas.length}/${Math.min(vagas.length, 60)} vagas com nota e motivo; ` +
            `campos do perfil presentes: ${campos.length}/5`);
if (!validas.length || campos.length < 5) process.exit(1);
console.log("OK: a análise com IA da página funciona.");
