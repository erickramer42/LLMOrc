files=$(grep -oE '"file": *"[^"]*"' "$DB" | sed -E 's/"file": *"(.*)"/\1/' |
    tr '\\' '/' | grep -E '/(core|surrogate|cli|app)/|/third_party/wamr_port\.c$' | grep -E '\.(c|cc|cpp|cxx)$' |
    grep -vF "/$TREE/" | grep -vE '/third_party/(wamr/|[^w])' | sort -u)
if [ -z "$files" ]; then
