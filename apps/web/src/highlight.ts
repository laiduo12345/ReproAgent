import hljs from "highlight.js/lib/common";
import "highlight.js/styles/github-dark.css";
export function paint(text: string, lang: string) {
  return hljs.getLanguage(lang) ? hljs.highlight(text, { language: lang, ignoreIllegals: true }).value : null;
}
