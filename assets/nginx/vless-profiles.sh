#!/usr/bin/env bash
# Generated: 18:41.13.12.2026

# Генерирует сегмент из 12 различных латинских букв в смешанном регистре.
random_vless_path_segment() {
    local segment
    while true; do
        segment=$(openssl rand -base64 64 | LC_ALL=C awk '
            {
                for (i = 1; i <= length($0) && length(result) < 12; i++) {
                    letter = substr($0, i, 1)
                    if (letter !~ /[A-Za-z]/ || seen[tolower(letter)]++) continue
                    result = result letter
                }
            }
            END {
                if (length(result) == 12 && result ~ /[A-Z]/ && result ~ /[a-z]/) print result
            }
        ') || return 1
        if [[ -n "$segment" ]]; then
            printf '%s\n' "$segment"
            return
        fi
    done
}

prepare_additional_vless_profiles() {
    local number transport name profile_port path prefix count

    VLESS_EXTRA_NAMES=()
    VLESS_EXTRA_TRANSPORTS=()
    VLESS_EXTRA_PORTS=()
    VLESS_EXTRA_PATHS=()
    for transport in ws xhttp; do
        count=6
        [[ "$transport" == xhttp ]] && count=3
        for (( number=1; number<=count; number++ )); do
            if [[ "$transport" == ws ]]; then
                name="Cascade-to-$number"
                (( number > 3 )) || name="⛓️ Cascade-to-N-$number"
                while true; do
                    prefix=$(gen_random_string 5 'a-zA-Z') || return 1
                    path="$WS_PATH_LEADING/$prefix"
                    reserve_path "$path" exact "$WS_PATH_LEADING" && break
                done
            else
                name="XHTTP N$number"
                while true; do
                    prefix=$(random_vless_path_segment) || return 1
                    path="/$prefix$XHTTP_PATH_LEADING"
                    reserve_path "$path" prefix && break
                done
            fi
            profile_port=""
            set_port profile_port "$name" "" 0
            VLESS_EXTRA_NAMES+=("$name")
            VLESS_EXTRA_TRANSPORTS+=("$transport")
            VLESS_EXTRA_PORTS+=("$profile_port")
            VLESS_EXTRA_PATHS+=("$path")
        done
    done
}

render_additional_vless_sql() {
    local index name transport port path tag options alpn group_id
    for index in "${!VLESS_EXTRA_NAMES[@]}"; do
        name="${VLESS_EXTRA_NAMES[index]}"
        transport="${VLESS_EXTRA_TRANSPORTS[index]}"
        port="${VLESS_EXTRA_PORTS[index]}"
        path="${VLESS_EXTRA_PATHS[index]}"
        tag="in-$port-tcp"
        group_id=$(openssl rand -hex 8) || return 1
        if [[ "$transport" == ws ]]; then
            options='"sockopt":{"trustedXForwardedFor":["X-Forwarded-For"]},"wsSettings":{"acceptProxyProtocol":false,"path":"'"$path"'","host":"'"$DOMAIN"'"}'
            alpn='["http/1.1"]'
        else
            options='"xhttpSettings":{"path":"'"$path"'","mode":"stream-up"},"sockopt":{"trustedXForwardedFor":["X-Forwarded-For"]}'
            alpn='["h2","http/1.1"]'
        fi
        cat <<EOF
INSERT INTO inbounds (user_id, up, down, total, remark, enable, expiry_time, listen, port, protocol, settings, stream_settings, tag, sniffing)
VALUES (1, 0, 0, 0, '$name', 0, 0, '127.0.0.1', $port, 'vless',
        '{"clients":[],"decryption":"none","fallbacks":[]}',
        '{"network":"$transport","security":"none",$options}', '$tag',
        '{"enabled":true,"destOverride":["http","tls","quic"]}');
INSERT INTO hosts (inbound_id, group_id, sort_order, remark, address, port, security, fingerprint, alpn, path)
VALUES ((SELECT id FROM inbounds WHERE tag='$tag'), '$group_id', 0, '$name', '$DOMAIN', 443, 'tls', 'firefox', '$alpn', '$path');
EOF
    done
}

render_additional_vless_locations() {
    local template="$1" index path port ws_location xhttp_location
    [[ $(grep -Fxc '    # __ADDITIONAL_VLESS_LOCATIONS__' "$template") == 1 ]] || return 1
    ws_location=$(sed -n '/^    location = __WS_PATH__ {$/,/^    }$/p' "$template")
    xhttp_location=$(sed -n '/^    location \^~ __XHTTP_PATH__ {$/,/^    }$/p' "$template")
    [[ "$ws_location" == *'proxy_pass http://127.0.0.1:__WS_PORT__;'* &&
       "$xhttp_location" == *'grpc_pass unix:/dev/shm/uds2023.sock;'* ]] || return 1
    for index in "${!VLESS_EXTRA_NAMES[@]}"; do
        path="${VLESS_EXTRA_PATHS[index]}"
        port="${VLESS_EXTRA_PORTS[index]}"
        if [[ "${VLESS_EXTRA_TRANSPORTS[index]}" == ws ]]; then
            printf '%s\n\n' "$ws_location" | sed -e "s|__WS_PATH__|$path|g" -e "s|__WS_PORT__|$port|g"
        else
            printf '%s\n\n' "$xhttp_location" | sed -e "s|__XHTTP_PATH__|$path/|g" \
                -e "s|grpc_pass unix:/dev/shm/uds2023.sock;|grpc_pass grpc://127.0.0.1:$port;|"
        fi
    done
}
