// Ported from Anthropic's security-guidance plugin (hooks/patterns.py, Apache-2.0):
// https://github.com/anthropics/claude-plugins-official/tree/main/plugins/security-guidance

type Rule = { name: string; path?: (p: string) => boolean; re: RegExp; reminder: string };

const JS = /\.(js|jsx|ts|tsx|mjs|cjs|mts|cts|vue|svelte)$/;
const PY = /\.(py|pyi|ipynb)$/;
const DOC = /\.(md|mdx|txt|rst|json|ya?ml)$/;
const js = (p: string) => JS.test(p);
const py = (p: string) => PY.test(p);
const code = (p: string) => !DOC.test(p);
const ARGS = String.raw`(?:[^()]|\([^()]*\)){0,400}`;

const DESERIALIZE =
	"Loading pickle data (or cPickle, cloudpickle, dill, marshal, shelve, joblib, pandas.read_pickle, numpy with allow_pickle=True) from untrusted sources runs arbitrary code. Prefer JSON or msgspec for data, or a schema-validated loader (pydantic, msgspec.Struct). If the source is trusted, say so in a comment.";
const YAML =
	"yaml.load() and yaml.unsafe_load() run arbitrary Python through !!python/object tags. Use yaml.safe_load(), then validate the result against a schema if you need typed objects.";

export const RULES: Rule[] = [
	{
		name: "github_actions_workflow",
		path: (p) => /\.github\/workflows\/[^/]+\.ya?ml$/.test(p),
		re: /[\s\S]/,
		reminder:
			"You are editing a GitHub Actions workflow. Never put untrusted input (issue/PR titles and bodies, comment bodies, commit messages, head refs, author names, client_payload fields) straight into `run:` or `ref:`. Pass it through `env:` and quote it: `env: TITLE: ${{ github.event.issue.title }}` then `run: echo \"$TITLE\"`. Validate client_payload.pr_number against ^[0-9]+$ before using it in a ref.",
	},
	{
		name: "child_process_exec",
		path: js,
		re: /child_process\.exec|execSync\(|(?<![\w.])exec\(/,
		reminder:
			"child_process.exec() runs a shell string, so interpolated input can inject commands. Use execFile() or spawn() with an argument array.",
	},
	{
		name: "new_function_injection",
		path: js,
		re: /new Function(?:Constructor|Ctor)?(?![\w$])/,
		reminder:
			"new Function() with interpolated strings is code injection. Use obj[key], a reduce over path parts, or a safe expression parser.",
	},
	{
		name: "eval_injection",
		path: code,
		re: /(?<![\w.$])eval\(/,
		reminder:
			"eval() runs arbitrary code. Use JSON.parse() for data, ast.literal_eval() for Python literals, or a safe parser. If it is needed and safe, say why in a comment.",
	},
	{
		name: "react_dangerously_set_html",
		path: js,
		re: /dangerouslySetInnerHTML/,
		reminder: "dangerouslySetInnerHTML with untrusted content is XSS. Sanitize with DOMPurify or render text instead.",
	},
	{
		name: "document_write_xss",
		path: js,
		re: /document\.write/,
		reminder: "document.write() is an XSS sink. Build nodes with createElement() and appendChild().",
	},
	{
		name: "innerHTML_xss",
		path: js,
		re: /\.innerHTML ?=(?!=)/,
		reminder: "Assigning innerHTML with untrusted content is XSS. Use textContent, or sanitize with DOMPurify.",
	},
	{
		name: "outerHTML_xss",
		path: js,
		re: /\.outerHTML ?=(?!=)/,
		reminder: "Assigning outerHTML is an XSS sink like innerHTML. Use textContent, or sanitize with DOMPurify.",
	},
	{
		name: "insertAdjacentHTML_xss",
		path: js,
		re: /\.insertAdjacentHTML\(/,
		reminder: "insertAdjacentHTML is an XSS sink. Use insertAdjacentText(), or sanitize with DOMPurify.",
	},
	{
		name: "pickle_deserialization",
		path: py,
		re: /(?<!\w)pickle\.(loads?|Unpickler)\b|(?<!\w)pkl_load\(/,
		reminder: DESERIALIZE,
	},
	{ name: "pickle_variants_load", re: /\b(cPickle|cloudpickle|dill)\.loads?\s*\(/, reminder: DESERIALIZE },
	{ name: "marshal_loads", re: /\bmarshal\.loads?\s*\(/, reminder: DESERIALIZE },
	{ name: "shelve_open", re: /\bshelve\.open\s*\(/, reminder: DESERIALIZE },
	{
		name: "pickle_wrapper_load",
		re: new RegExp(
			String.raw`\bjoblib\.load\s*\(|\b(?:pd|pandas)\.read_pickle\s*\(|\.cloudpickle_load\s*\(|\b(?:np|numpy)\.load\s*\(${ARGS}allow_pickle\s*=\s*True`,
		),
		reminder: DESERIALIZE,
	},
	{
		name: "torch_unsafe_load",
		re: new RegExp(String.raw`(?:\btorch\.load|\.torch_load)\s*\((?!${ARGS}weights_only\s*=\s*True)`),
		reminder:
			"torch.load() unpickles arbitrary objects unless weights_only=True. Pass weights_only=True when the file holds tensors and plain data.",
	},
	{
		name: "unsafe_yaml_load",
		re: new RegExp(String.raw`\byaml\.load\s*\((?!${ARGS}\bC?Safe)`),
		reminder: YAML,
	},
	{ name: "yaml_unsafe_load_variants", re: /(?:\byaml\.unsafe_load|\.yaml_unsafe_load)\s*\(/, reminder: YAML },
	{
		name: "os_system_injection",
		path: py,
		re: /\bos\.system\s*\(|from os import system/,
		reminder: "os.system() runs a shell. Use subprocess.run([...]) with an argument list.",
	},
	{
		name: "python_subprocess_shell",
		re: /subprocess\.(?:run|call|Popen|check_output|check_call)\(.*shell\s*=\s*True/,
		reminder:
			"subprocess with shell=True allows command injection. Pass an argument list without shell: subprocess.run([\"ls\", path]).",
	},
	{
		name: "go_exec_shell_injection",
		re: /exec\.Command\(\s*"(?:sh|bash|\/bin\/sh|\/bin\/bash)"/,
		reminder:
			'exec.Command("sh", "-c", ...) allows command injection. Call the program directly with separate arguments: exec.Command("ping", "-c", "1", host).',
	},
	{
		name: "node_createcipher_no_iv",
		re: /\bcrypto\.(createCipher|createDecipher)\b/,
		reminder: "Use crypto.createCipheriv()/createDecipheriv(). createCipher has no IV and an MD5-based key derivation.",
	},
	{
		name: "aes_ecb_mode",
		re: /\bAES\.MODE_ECB\b|\bmodes\.ECB\s*\(|["']aes-\d+-ecb["']/,
		reminder: "ECB mode leaks plaintext structure. Use AES-GCM.",
	},
	{
		name: "tls_verification_disabled",
		re: /\bverify\s*=\s*False\b|rejectUnauthorized\s*:\s*false|InsecureSkipVerify\s*:\s*true|NODE_TLS_REJECT_UNAUTHORIZED\s*=\s*["']?0|ssl\._create_unverified_context|check_hostname\s*=\s*False/,
		reminder:
			"Don't turn off TLS verification; it allows man-in-the-middle attacks. Add the dev CA to the trust store instead.",
	},
	{
		name: "xml_unsafe_parse",
		re: /\b(xml\.etree\.ElementTree|ElementTree|ET)\.(parse|fromstring|XML)\s*\(|\bminidom\.(parse|parseString)\s*\(|\bxml\.sax\.(parse|make_parser)\b/,
		reminder: "Python's stdlib XML parsers allow XXE and entity bombs. Use defusedxml for untrusted XML.",
	},
	{
		name: "script_src_without_sri",
		re: /<script\s+(?![^>]{0,400}integrity\s*=)[^>]{0,200}src\s*=\s*["'](?:https?:)?\/\/[^"']{1,300}["'][^>]{0,100}>/,
		reminder: 'Add integrity="sha384-..." crossorigin="anonymous" to external script tags.',
	},
];

export function matchRules(path: string, text: string): Rule[] {
	return RULES.filter((r) => (!r.path || r.path(path)) && r.re.test(text));
}
