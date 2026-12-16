#!/usr/bin/env bash
# ビューアを動かすのに必要なものを確かめ、--install で入れて起動まで行う（macOS / Linux）
#   ./bootstrap.sh                     確認だけ（何も変えない）
#   ./bootstrap.sh --install           足りないものを入れ、Docker を起動し、python3 hostctl.py setup まで行う
#   ./bootstrap.sh --install --gcloud  Google Cloud CLI も入れる
# 終了コード: 0 完了（確認だけのときは不足なし） / 1 失敗 / 3 本人の操作が必要（表示したコマンドを本人が実行） / 4 確認だけで不足あり
cd "$(dirname "$0")" || exit 1

INSTALL=0
GCLOUD=0
for a in "$@"; do
  case $a in
    --install) INSTALL=1 ;;
    --gcloud) GCLOUD=1 ;;
    -h|--help) sed -n '2,6p' "$0"; exit 0 ;;
    *) echo "不明な引数: $a" >&2; exit 2 ;;
  esac
done

OS=$(uname -s)
STEPS=()      # 実行するコマンド（順番どおり）
ROOT_PLAN=()
USER_CMD=""   # パスワードや画面操作が要るため本人に実行してもらうコマンド
ME=${SUDO_USER:-$(id -un)}
START_DOCKER="systemctl enable --now docker 2>/dev/null || service docker start"

have() { command -v "$1" >/dev/null 2>&1; }
show() { printf '  %-18s %s\n' "$1" "$2"; }
step() { STEPS+=("$1"); }

# macOS の /usr/bin/git・python3 は、開発ツールが無いと導入ダイアログを出すだけなので無いものとして扱う
clt_ok() { [ "$OS" != Darwin ] || xcode-select -p >/dev/null 2>&1; }
real() {
  local p
  p=$(command -v "$1" 2>/dev/null) || return 1
  case $p in /usr/bin/*) clt_ok ;; *) return 0 ;; esac
}
py_ok() { real python3 && python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' 2>/dev/null; }

# docker グループに入れた直後（ログインし直す前）でも使えるように sg を通す
in_docker_group() { [ "$OS" = Linux ] && id -nG "$ME" 2>/dev/null | tr ' ' '\n' | grep -qx docker; }
dk() {
  if docker info >/dev/null 2>&1 || ! in_docker_group || ! have sg; then docker "$@"
  else sg docker -c "docker $(printf '%q ' "$@")"; fi
}
docker_state() {
  have docker || { echo none; return; }
  dk compose version >/dev/null 2>&1 || { echo nocompose; return; }
  dk info >/dev/null 2>&1 || { echo stopped; return; }
  echo ok
}
wait_docker() {
  local i
  for i in $(seq 1 "$1"); do dk info >/dev/null 2>&1 && return 0; sleep 1; done
  echo "Docker が $1 秒以内に起動しません。$2" >&2
  return 3
}
gcloud_path() {
  command -v gcloud 2>/dev/null && return
  [ -x "$HOME/google-cloud-sdk/bin/gcloud" ] && echo "$HOME/google-cloud-sdk/bin/gcloud"
}

plan_mac() {
  local brew pkgs="" casks="" state
  brew=$(command -v brew 2>/dev/null)
  if [ -z "$brew" ]; then
    brew=$(ls /opt/homebrew/bin/brew /usr/local/bin/brew 2>/dev/null | head -n1)
    # 入れた直後の Homebrew は PATH に無いので、以後のシェルでも使えるようにする
    [ -n "$brew" ] && ! grep -qs 'brew shellenv' ~/.zprofile ~/.zshrc ~/.bash_profile &&
      step "echo 'eval \"\$($brew shellenv)\"' >> ~/.zprofile"
  fi
  [ -n "$brew" ] && eval "$("$brew" shellenv)"
  if real git; then show git "OK（$(git --version)）"; else show git "なし → brew install git"; pkgs="$pkgs git"; fi
  if py_ok; then show python3 "OK（$(python3 -V 2>&1)）"; else show python3 "なし → brew install python"; pkgs="$pkgs python"; fi
  show ssh "$(have ssh && echo OK || echo 'なし（macOS に標準で入っているはず）')"
  state=$(docker_state)
  case $state in
    ok) show Docker "OK（$(docker context show 2>/dev/null)）" ;;
    *)
      if [ -d /Applications/Docker.app ]; then
        show Docker "$([ $state = none ] && echo 未起動 || echo 停止中) → Docker Desktop を起動"
        step "open -a Docker && wait_docker 180 'Docker Desktop の画面で、初回の利用規約への同意が残っていないか確認してください。'"
      elif [ "$state" != none ] && have colima; then
        show Docker "停止中 → colima を起動"
        step "colima start && wait_docker 60 'colima status を確認してください。'"
      else
        show Docker "使えない（$state）→ colima（画面なし・ライセンス不要の Docker）を入れて起動"
        pkgs="$pkgs colima docker docker-compose"
        step 'mkdir -p ~/.docker/cli-plugins && ln -sfn "$(brew --prefix)/opt/docker-compose/bin/docker-compose" ~/.docker/cli-plugins/docker-compose'
        step "colima start && wait_docker 60 'colima status を確認してください。'"
      fi
      ;;
  esac
  if [ $GCLOUD = 1 ]; then
    if [ -n "$(gcloud_path)" ]; then show gcloud OK; else show gcloud "なし → brew install --cask gcloud-cli"; casks="gcloud-cli"; fi
  fi
  [ -n "$casks" ] && STEPS=("brew install --cask $casks" "${STEPS[@]}")
  [ -n "$pkgs" ] && STEPS=("brew install$pkgs" "${STEPS[@]}")
  if [ -z "$brew" ] && [ -n "$pkgs$casks" ]; then
    show Homebrew "なし → 本人が入れる（Mac のパスワードを聞かれます）"
    USER_CMD='/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'
  fi
}

plan_linux() {
  local pm sudo pkgs="" state root=()
  if have apt-get; then pm=apt; elif have dnf; then pm=dnf; elif have yum; then pm=yum; else pm=""; fi
  if [ "$(id -u)" = 0 ]; then sudo=""; elif have sudo && sudo -n true 2>/dev/null; then sudo="sudo "; else sudo=NONE; fi
  if real git; then show git "OK（$(git --version)）"; else show git なし; pkgs="$pkgs git"; fi
  if py_ok; then show python3 "OK（$(python3 -V 2>&1)）"; else show python3 "なし（3.8 以上が必要）"; pkgs="$pkgs python3"; fi
  if have ssh && have ssh-keyscan; then show ssh OK; else show ssh なし; pkgs="$pkgs $([ "$pm" = apt ] && echo openssh-client || echo openssh-clients)"; fi
  have curl || pkgs="$pkgs curl"
  if [ -n "$pkgs" ]; then
    case $pm in
      apt) root+=("apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq$pkgs ca-certificates") ;;
      dnf|yum) root+=("$pm install -y$pkgs") ;;
      *) echo "パッケージ管理（apt / dnf / yum）が見つかりません。次を手で入れてください:$pkgs" >&2; exit 1 ;;
    esac
  fi
  state=$(docker_state)
  case $state in
    ok) show Docker OK ;;
    none) show Docker "なし → Docker 公式のインストーラ（get.docker.com）で入れて起動"
          root+=("curl -fsSL https://get.docker.com -o /tmp/get-docker.sh && sh /tmp/get-docker.sh" "$START_DOCKER") ;;
    nocompose) show Docker "Compose v2 なし → docker-compose-plugin を入れる"
          if [ "$pm" = apt ]; then root+=("apt-get install -y -qq docker-compose-plugin || apt-get install -y -qq docker-compose-v2")
          else root+=("$pm install -y docker-compose-plugin"); fi ;;
    stopped) show Docker "停止中、または権限なし → 起動する"; root+=("$START_DOCKER") ;;
  esac
  if [ "$ME" != root ] && ! in_docker_group; then
    show "docker グループ" "$ME が入っていない → 追加（sudo なしで docker を使うため）"
    root+=("usermod -aG docker $ME")
  fi
  if [ ${#root[@]} -gt 0 ]; then
    if [ "$sudo" = NONE ]; then
      USER_CMD="sudo ./bootstrap.sh --install$([ $GCLOUD = 1 ] && echo ' --gcloud')"
      ROOT_PLAN=("${root[@]}")
    else
      local c; for c in "${root[@]}"; do step "${sudo}sh -c $(printf '%q' "$c")"; done
    fi
  fi
  if [ $GCLOUD = 1 ]; then
    local arch; arch=$(uname -m); case $arch in aarch64|arm64) arch=arm ;; esac
    if [ -n "$(gcloud_path)" ]; then show gcloud OK
    else
      show gcloud "なし → ~/google-cloud-sdk に展開（sudo 不要）"
      step "curl -fsSL https://dl.google.com/dl/cloudsdk/channels/rapid/downloads/google-cloud-cli-linux-$arch.tar.gz | tar -xz -C \"\$HOME\""
    fi
  fi
}

echo "■ 確認（$OS）"
case $OS in
  Darwin) plan_mac ;;
  Linux) plan_linux ;;
  *) echo "macOS と Linux だけに対応しています（Windows は WSL2 の Linux で実行してください）" >&2; exit 1 ;;
esac

if [ -n "$USER_CMD" ]; then
  echo
  echo "■ 本人の操作が必要です（パスワードを聞かれるため、ご自身のターミナルで実行してください）"
  for s in "${ROOT_PLAN[@]}"; do echo "  （root で実行される内容）$s"; done
  echo "  $USER_CMD"
  echo "  終わったら、もう一度 ./bootstrap.sh --install を実行します。"
  exit 3
fi

if [ $INSTALL = 0 ]; then
  if [ ${#STEPS[@]} -eq 0 ]; then echo; echo "結果: 不足なし。python3 hostctl.py setup で起動できます。"; exit 0; fi
  echo; echo "■ --install で実行するコマンド"
  for s in "${STEPS[@]}"; do echo "  $s"; done
  exit 4
fi

# sudo で呼ばれたときは root の作業だけ行い、残り（gcloud・setup）は本人の権限で続けてもらう
if [ -n "${SUDO_USER:-}" ]; then
  for s in "${STEPS[@]}"; do
    case $s in curl*google-cloud-cli*) continue ;; esac
    echo "+ $s"; eval "$s" || { echo "失敗しました: $s" >&2; exit 1; }
  done
  echo; echo "root の作業が終わりました。続きは sudo を付けずに ./bootstrap.sh --install$([ $GCLOUD = 1 ] && echo ' --gcloud') を実行してください。"
  exit 0
fi

for s in "${STEPS[@]}"; do
  echo "+ $s"
  eval "$s"
  rc=$?
  [ $rc = 3 ] && exit 3
  [ $rc = 0 ] || { echo "失敗しました（rc=$rc）: $s" >&2; exit 1; }
done

echo; echo "■ ビューアの起動"
exec python3 hostctl.py setup
