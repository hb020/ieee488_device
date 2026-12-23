#!/usr/bin/env bash
set -o pipefail
export LC_ALL=C

fail() {
    printf '%s: %s\n' "${0##*/}" "$*" >&2
    exit 1
}

if [[ $# -eq 1 && $1 == --help ]]; then
    printf 'Usage: %s INPUT.vcd\n' "$0"
    exit 0
fi
[[ $# -eq 1 ]] || fail "usage: $0 INPUT.vcd"
input=$1
input_name=${input##*/}
output_dir=${input%"$input_name"}
output=${output_dir}${input_name%.*}.csv
[[ -f $input && -r $input ]] || fail "cannot read capture: $input"
[[ ! $input -ef $output ]] || fail "output would replace the input capture: $output"
[[ ! -L $output && ( ! -e $output || -f $output ) ]] ||
    fail "output is not a regular file: $output"
command -v sigrok-cli >/dev/null || fail "sigrok-cli not found on PATH"

decoder=ieee488:dio1=DIO1:dio2=DIO2:dio3=DIO3:dio4=DIO4:dio5=DIO5:dio6=DIO6:dio7=DIO7:dio8=DIO8:eoi=EOI:dav=DAV:nrfd=NRFD:ndac=NDAC:ifc=IFC:srq=SRQ:atn=ATN:ren=REN

# Like visatest, import at the capture rate rather than DSView's VCD tick rate.
timing=$(awk -v decoder="$decoder" '
    BEGIN {
        hz["hz"]=1; hz["khz"]=1e3; hz["mhz"]=1e6; hz["ghz"]=1e9
        ticks["s"]=1; ticks["ms"]=1e3; ticks["us"]=1e6; ticks["ns"]=1e9
        ticks["ps"]=1e12; ticks["fs"]=1e15
    }
    $1 == "Acquisition" && $4 == "channels" && $5 == "at" {
        samplerate = $6 * hz[tolower($7)]
    }
    $1 == "$timescale" && $2 > 0 { tickrate = ticks[$3] / $2 }
    $1 == "$var" && $3 == 1 { signals[$5] = 1 }
    $1 == "$enddefinitions" { header = 1; exit }
    END {
        if (!header || !tickrate) exit 1
        count = split(decoder, mapping, ":")
        for (i = 2; i <= count; i++) {
            split(mapping[i], channel, "=")
            if (!(channel[2] in signals)) {
                print "Missing VCD channel: " channel[2] > "/dev/stderr"
                exit 1
            }
        }
        if (!samplerate)
            print "No DSView sample rate found; decoding at VCD resolution." > "/dev/stderr"
        factor = samplerate > 0 ? int(tickrate / samplerate) : 1
        if (factor < 1) factor = 1
        printf "%.0f %.15g\n", factor, factor / tickrate
    }
' < "$input") || fail "invalid visatest VCD header: $input"
read -r downsample seconds_per_sample <<< "$timing"

# Keep the previous CSV until decoding and writing have both succeeded.
tmp_output=$(mktemp -- "${output_dir}.decode_vcd.XXXXXX") ||
    fail "cannot create temporary output for: $output"
trap 'rm -f -- "$tmp_output"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# EOI spans may be reported after the bytes they cover; sort by start sample.
if ! sigrok-cli -I "vcd:downsample=$downsample:skip=0" --input-file="$input" \
    -P "$decoder" -A ieee488=raws:gpib:eois --protocol-decoder-samplenum |
    sort -n |
    awk -v period="$seconds_per_sample" '
        function emit_byte(    text) {
            if (raw == "") return
            text = decoded == "" ? raw : decoded
            gsub(/"/, "\"\"", text)
            text = "\"" text "\""
            printf "%.15g,%.15g,%s,%s,%d\n", start * period, finish * period,
                atn ? text : "", atn ? "" : text, (start <= eoi_until)
        }
        BEGIN {
            print "start_s,end_s,command,data,eoi"
            start = eoi_until = -1
        }
        !match($0, /^[0-9]+-[0-9]+ [^[:space:]]+: /) {
            print "Unexpected sigrok annotation: " $0 > "/dev/stderr"
            exit 1
        }
        {
            split($1, samples, "-")
            sample = samples[1] + 0
            if (sample != start) {
                emit_byte()
                start = sample
                raw = decoded = ""
            }
            label = substr($0, RLENGTH + 1)
            if (label == "EOI") {
                eoi_until = samples[2] + 0
            } else if (label ~ /^\/?[0-9a-f][0-9a-f]$/) {
                atn = substr(label, 1, 1) == "/"
                raw = "0x" substr(label, atn ? 2 : 1)
                finish = samples[2] + 0
            } else {
                decoded = label
            }
        }
        END { emit_byte() }
    ' >"$tmp_output"; then
    fail "could not export decoded annotations from: $input"
fi

mv -f -- "$tmp_output" "$output" || fail "cannot replace output: $output"
trap - EXIT
printf 'Wrote %s\n' "$output"
