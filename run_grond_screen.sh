#!/bin/bash
# Inversioni composite LF con la STF risonante normalizzata
# (stf_config: normalization sum, cutoff 6 tau, taper 1 tau).
# Uno screen per evento: grond go, poi grond report.
# Gira sul server con il venv grond_composite_mw.
# Commenta gli eventi che non vuoi lanciare.

# venv con pyrocko/grond del branch vlp-mw-normalization
VENV=/home/giacomo/jackhd/giacomo/venvs/grond_composite_mw
# suffisso dei config e prefisso dei run (= name_template nei config)
CONFIG_SUFFIX=composite.LF.sum6tau.gronf
RUN_PREFIX=cmt_composite_LF_sum6tau

# lavora sempre nella cartella del repository (CONFIG/, runs/, errors.log)
cd "$(dirname "$0")" || exit 1

events=(
  "flegrei_2018_09_18_21_36_41"
  "flegrei_2023_06_11_06_44_25"
#  "flegrei_2023_09_07_17_45_28"   # manca il config sum6tau
  "flegrei_2023_09_26_07_10_29"
  "flegrei_2023_10_02_20_08_26"
  "flegrei_2024_04_27_03_44_56"
  "flegrei_2024_05_22_06_28_00"
  "flegrei_2024_06_08_01_52_04"
  "flegrei_2024_06_18_01_58_24"
  "flegrei_2024_07_26_11_46_21"
  "flegrei_2024_08_30_19_23_15"
  "flegrei_2025_02_16_14_30_02"
  "flegrei_2025_03_13_00_25_02"
#  "flegrei_2025_03_14_18_44_10"   # manca il config sum6tau
  "flegrei_2025_06_30_10_47_11"
  "flegrei_2025_07_18_07_14_22"
  "flegrei_2025_08_28_19_53_23"
  "flegrei_2025_09_01_15_22_01"
  "flegrei_2025_10_12_13_35_50"
  "flegrei_2026_05_21_03_50_52"
  "flegrei_2026_07_31_20_00_09"
)

if [ ! -f "${VENV}/bin/activate" ]; then
  echo "venv non trovato: ${VENV}"
  exit 1
fi

> errors.log
echo "Composite LF sum6tau inversion" >> errors.log
echo "----------------------------" >> errors.log

for ev in "${events[@]}"; do
  gronf_name="$(echo "$ev" | sed 's/flegrei_/flegrei./; s/_/./g').${CONFIG_SUFFIX}"
  if [ ! -f "CONFIG/${gronf_name}" ]; then
    echo "[ERROR] $ev: config CONFIG/${gronf_name} non trovato" >> errors.log
    echo "Saltato: $ev (config mancante)"
    continue
  fi

  screen -dmS "$ev" bash -c "
    # un thread per processo: gli eventi girano in parallelo
    export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1

    source ${VENV}/bin/activate
    if [ \$? -ne 0 ]; then echo '[ERROR] $ev: attivazione venv fallita' >> errors.log; exit 1; fi

    grond go CONFIG/${gronf_name} ${ev} --force
    if [ \$? -ne 0 ]; then echo '[ERROR] $ev: grond go fallito' >> errors.log; exit 1; fi

    grond report runs/${RUN_PREFIX}_${ev}.grun/
    if [ \$? -ne 0 ]; then echo '[ERROR] $ev: grond report fallito' >> errors.log; exit 1; fi

    echo '[OK] $ev: completato' >> errors.log
  "
  echo "Avviato: $ev"
done
