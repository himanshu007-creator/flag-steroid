#!/usr/bin/env sh
# Export the icon set as self-animating SVGs (SMIL, currentColor, no runtime). MIT, generativeicons.com.
# usage: sh scripts/icons.sh   (needs npx)
set -e
out=flag_steroid/views/static/icons
mkdir -p "$out"
# name=library-id
for pair in overview=dashboard flags=feature-flag live=voice-activity identities=users experiments=lab-flask changes=version-history debt=trash drift=git-compare guard=shield whatif=magic-wand doctor=stethoscope settings=settings \
  sun=sun moon=moon menu=menu chevron-left=chevron-left search=search copy=copy check=check warn=priority-alert x=close external=external-link bell=bell-ring play=play-pause refresh=refresh arrow-right=arrow-right download=download filter=filter sparkle=sparkle rocket=getting-started home=flag heatmap=heatmap kanban=kanban-board split=split-view segments=group-chat traits=file-tag toggle=flash-toggle; do
  name=${pair%%=*}; id=${pair#*=}
  npx -y generative-icons@0.1.2 export "$id" --trigger auto --weight 2 | python3 -c "import json,sys; sys.stdout.write(json.load(sys.stdin)['svg'])" > "$out/$name.svg"
  printf '%s ' "$name"
done
echo; ls "$out" | wc -l
