// テーマ（既定はダーク）。ちらつきを防ぐため head で同期的に読み込む（CSP によりインラインのスクリプトは使えない）。
document.documentElement.dataset.theme = localStorage.getItem("lv-theme") || "dark";
