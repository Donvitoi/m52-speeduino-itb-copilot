"""Glossário M52 202501.7: termo, caminho ou rótulo do TunerStudio, significado."""

GLOSSARY = (
    # Fase 1 — Escala, sensores, proteções e base em Speed Density.
    (
        "Lambda (λ)",
        "Lambda",
        "λ = AFR medido ÷ stoich. 1,00 é a mistura estequiométrica; abaixo de 1 é rica, acima é pobre.",
    ),
    (
        "stoich",
        "Settings → Engine Constants → Stoichiometric ratio",
        "Referência da escala da sonda. O INI usa esse valor tanto na leitura de λ quanto no alvo.",
    ),
    (
        "EGO Display / LAMBDA",
        "Tuning → Lambda Target Table",
        "A opção de exibição depende do projeto. Exibir λ não calibra a sonda nem muda o combustível.",
    ),
    (
        "egoType",
        "Tuning → AFR/O2 → Sensor Type",
        "Wide Band identifica a sonda de banda larga. O tipo de sensor não garante a escala correta.",
    ),
    (
        "Calibração da wideband",
        "Tools → Calibrate AFR Sensor",
        "Relaciona a saída do controlador da sonda ao AFR. Uma leitura no limite não quantifica o desvio.",
    ),
    (
        "MAP / Baro",
        "Tools → Calibrate Pressure Sensors",
        "MAP é a pressão absoluta no coletor. Baro é a pressão atmosférica local. Ambas são medidas em kPa.",
    ),
    (
        "useExtBaro",
        "Tools → Calibrate Pressure Sensors → Use external Baro sensor",
        "Identifica o uso de um sensor externo para acompanhar a pressão atmosférica.",
    ),
    (
        "KOEO",
        "Engine MAP / Baro Pressure",
        "Ignição ligada e motor parado. Diferença acima de 5 kPa entre os dois canais é sinal de revisão.",
    ),
    (
        "tpsMin / tpsMax",
        "Tools → Calibrate TPS",
        "Definem os extremos do sensor da borboleta. Em um TPS invertido, a leitura bruta diminui na abertura.",
    ),
    (
        "TPS ADC / TPS",
        "TPS ADC / Throttle Position",
        "ADC é a leitura elétrica de 0 a 255. O TPS em % já inclui a calibração e a curva não linear, se ativa.",
    ),
    (
        "ADCFILTER_TPS",
        "Tools → Set analog sensor filters → Throttle Position sensor",
        "Filtra ruído do sinal de posição. A filtragem também pode atrasar a resposta observada no log.",
    ),
    (
        "m52TpsFailEnable",
        "M52 Advanced → Master Feature Switches, Failsafe & Rev Hyst → TPS ADC Plausibility Failsafe",
        "Detecta leituras elétricas implausíveis. Com falha confirmada, a carga ITB passa a depender do MAP.",
    ),
    (
        "tpsFailMinAdc / tpsFailMaxAdc",
        (
            "M52 Advanced → Master Feature Switches, Failsafe & Rev Hyst → "
            "TPS Valid Min Raw ADC (0-255) / TPS Valid Max Raw ADC (0-255)"
        ),
        "Limites elétricos de plausibilidade. Não são os pontos de calibração de 0% e 100% de abertura.",
    ),
    (
        "tpsFailFallbackPct",
        "M52 Advanced → Master Feature Switches, Failsafe & Rev Hyst → TPS Fault Fallback (0=Auto MAP)",
        "TPS substituto durante a falha. Esse valor não comprova a posição física da borboleta.",
    ),
    (
        "Calibração de CLT e IAT",
        "Tools → Calibrate Temperature Sensors",
        "Converte o sinal dos termistores em temperatura. As curvas do ar e do líquido podem ser diferentes.",
    ),
    (
        "CLT / IAT",
        "Coolant Temp / Inlet Air Temp",
        "Temperaturas do líquido de arrefecimento e do ar de admissão. CLT ≥ 103 °C é um alerta crítico.",
    ),
    (
        "Battery V",
        "Tools → Calibrate Voltage Reading",
        "Tensão registrada pela ECU. A compensação do tempo de abertura dos injetores depende dela.",
    ),
    (
        "m52ChargeTempEnable",
        "M52 Advanced → Master Feature Switches, Failsafe & Rev Hyst → Charge Temp Blending (IAT/CLT)",
        "Estima a temperatura da carga com IAT e CLT. O aquecimento da admissão pode parecer erro de VE.",
    ),
    (
        "ctCltWeightLow / ctCltWeightHigh",
        "M52 Advanced → Charge Temp Blending (IAT/CLT) → CLT Weight %",
        "Peso da CLT por rotação nas curvas de baixa e alta carga. M52 Charge Temp é a estimativa resultante.",
    ),
    (
        "resetControl",
        "Settings → Reset Control → Control Type",
        "Proteção contra reinício pela interface serial. O valor no mapa não comprova a proteção elétrica.",
    ),
    (
        "engineProtectType / hardCutType",
        "Tuning → Engine Protection → Common Engine Protection → Protection Cut / Cut method",
        "Referência deste M52 com catalisador: Fuel Only e Full. Spark Only pode enviar combustível ao escape.",
    ),
    (
        "m52RevHystEnable",
        "M52 Advanced → Master Feature Switches, Failsafe & Rev Hyst → Rev Limiter Fine Soft + Hysteresis",
        "Habilita o ajuste fino do limite suave e a diferença entre as rotações de corte e de liberação.",
    ),
    (
        "SoftRevLim",
        "Tuning → Engine Protection → Rev Limiters → Soft rev limit",
        "Limite suave de base. No perfil M52, 6.600 RPM mais 50 RPM de ajuste fino resultam em 6.650 RPM.",
    ),
    (
        "m52SoftLimFineRpm",
        "M52 Advanced → Master Feature Switches, Failsafe & Rev Hyst → Soft Limit Fine Offset (+RPM)",
        "Acréscimo em RPM ao limite suave. Não desloca o limite de corte total.",
    ),
    (
        "hardRevLim",
        "Tuning → Engine Protection → Rev Limiters → Fixed Rev limit",
        "Limite fixo de corte total. A referência deste projeto é 6.800 RPM, não uma meta de coleta.",
    ),
    (
        "m52RevLimHystRpm",
        "M52 Advanced → Master Feature Switches, Failsafe & Rev Hyst → Hard Cut Hysteresis (RPM)",
        "Evita alternar o corte perto do limite. Com 6.800 RPM e histerese de 120 RPM, a liberação é a 6.680 RPM.",
    ),
    # Fase 2 — Origem da carga e pontos de transição.
    (
        "m52ItbLoadEnable",
        "M52 Advanced → Master Feature Switches, Failsafe & Rev Hyst → ITB Blended Load (Fuel VE/AFR)",
        "Stage A usa MAP em kPa. No Stage B, a carga híbrida das borboletas individuais combina MAP e TPS em %.",
    ),
    (
        "m52NlTpsEnable",
        "M52 Advanced → Master Feature Switches, Failsafe & Rev Hyst → Non-Linear TPS Curve",
        "Remapeia o TPS antes do cálculo ITB. Um ponto medido na escala linear pode mudar na escala mapeada.",
    ),
    (
        "nlTpsRawBins / nlTpsOutVals",
        "M52 Advanced → Non-Linear TPS Curve → Raw TPS % / Mapped TPS %",
        "Oito pares de entrada e saída em %. Raw TPS aqui é o TPS linear calibrado, não o ADC bruto.",
    ),
    (
        "itbBaroSwitchPct",
        "M52 Advanced → ITB Blended Load Settings → Baro Saturation Threshold (%Baro)",
        "Limite da parcela MAP. Com Baro de 92 kPa e 90%, o cálculo inteiro usa 82 kPa. Não é um valor fixo.",
    ),
    (
        "itbRpmBins / itbSwitchTps",
        "M52 Advanced → ITB Switchpoint Curve (TPS vs RPM) → RPM / Switch TPS %",
        "Seis rotações em ordem crescente e o TPS de transição em cada uma. Um valor extrapolado não é medição.",
    ),
    # Fase 3 — Mistura MAP/TPS e eixos do Stage B.
    (
        "itbBlendBand",
        "M52 Advanced → ITB Blended Load Settings → Smooth Blend Half-Band (%TPS)",
        "Meia largura da transição entre MAP e Alpha-N. Com centro em 10% e banda de 2%, a faixa vai de 8% a 12%.",
    ),
    (
        "itbSwitchLoad",
        "M52 Advanced → ITB Switch Load Curve (%Load vs RPM) → VE Switch Load %",
        "Carga que separa as parcelas MAP e TPS. Uma referência de 50% de carga não significa 50 kPa nem 50% de TPS.",
    ),
    (
        "fuelLoad / m52ItbLoad",
        "FuelLoad / M52 ITB Load",
        "FuelLoad é o eixo usado na consulta de VE. Em ITB, representa % de carga mesmo se o log indicar kPa.",
    ),
    (
        "m52StatusFlags",
        "M52 Status Flags",
        "O bit 0 inclui transição e Alpha-N. O bit 1 indica falha de TPS; o bit 5, corte de giro retido.",
    ),
    (
        "lambdaTable / loadBinsAFR",
        "Tuning → Lambda Target Table → Lambda Table",
        "Alvo de λ por RPM e carga de combustível. A grade de alvos pode ter pontos diferentes da grade de VE.",
    ),
    (
        "afrTable / rpmBinsAFR",
        "Tuning → AFR Target Table → AFR Table",
        "Outra escala da mesma tabela de alvos. O INI calcula o alvo em λ dividindo o alvo em AFR por stoich.",
    ),
    # Fase 4 — Evidência de VE, não comandos de gravação.
    (
        "veTable / fuelLoadBins",
        "Tuning → VE Table → Fuel Load:",
        "A tabela de eficiência volumétrica tem 16 × 16 células. RPM é o eixo horizontal e carga é o vertical.",
    ),
    (
        "VE1 / rpmBins",
        "3D Tuning Maps → Fuel Table",
        "VE1 é o valor interpolado da tabela principal. Entre quatro nós, a leitura não identifica um único nó errado.",
    ),
    (
        "Lambda medida e alvo",
        "Lambda / Lambda Target",
        "Acima do alvo, a leitura é mais pobre que a meta; abaixo, mais rica. Corte e atraso da sonda podem enganar.",
    ),
    (
        "VEAL / VE Analyze Live",
        "Minimum CLT / Accel Flag / ASE Flag / Overrun",
        "Filtros do analisador do TunerStudio. As amostras de aquecimento, aceleração e corte não representam VE estável.",
    ),
    (
        "Sincronismo",
        "Sync status / Sync Loss # / Engine",
        "O primeiro canal indica sincronismo; o segundo conta perdas. Engine registra também regimes transitórios.",
    ),
    (
        "PW / Duty Cycle",
        "Pulse Width / Duty Cycle",
        "PW é a duração do pulso em ms. Duty Cycle é a fração do ciclo disponível ocupada pela injeção.",
    ),
    # Fase 5 — Malha fechada e atraso da sonda.
    (
        "egoAlgorithm",
        "Tuning → AFR/O2 → Algorithm",
        "O PID usa o erro atual, o erro acumulado e a velocidade de mudança para corrigir a mistura.",
    ),
    (
        "egoLimit / egoCount",
        "Tuning → AFR/O2 → Controller Auth +/- / Ignition Events per Step",
        "O primeiro limita a correção em ±%. O segundo conta eventos de ignição entre avaliações, não milissegundos.",
    ),
    (
        "ego_min_lambda / ego_max_lambda",
        "Tuning → AFR/O2 → Only correct above / and correct below",
        "Janela de leitura em que a correção é permitida na escala λ. Esses limites não são metas de mistura.",
    ),
    (
        "egoTemp / egoRPM / egoTPSMax",
        "Tuning → AFR/O2 → Active Above Coolant / Active Above RPM / Active Below TPS",
        "Condições de temperatura, rotação e abertura para a malha fechada. Uma delas isolada não comprova atuação.",
    ),
    (
        "egoMAPMin / egoMAPMax",
        "Tuning → AFR/O2 → Active Above MAP / Active Below MAP",
        "Esta janela usa pressão física no coletor, não a carga híbrida da tabela de VE.",
    ),
    (
        "ego_sdelay",
        "Tuning → AFR/O2 → EGO delay after start",
        "Espera após a partida, em segundos. É diferente do tempo de viagem dos gases até a sonda.",
    ),
    (
        "m52EgoDelayEnable",
        "M52 Advanced → Master Feature Switches, Failsafe & Rev Hyst → EGO Transport Delay",
        "Espaça as correções da sonda e inibe a malha fechada em alta carga. O bit 6 de M52 Status Flags indica a inibição.",
    ),
    (
        "egoDelayRpmBins / egoDelayMs",
        "M52 Advanced → EGO Transport Delay (ms vs RPM) → RPM / Delay (ms)",
        "Atraso estimado por RPM. A leitura atual de λ corresponde a uma injeção anterior, não à célula atual por padrão.",
    ),
    (
        "Gego / egoCorrection",
        "EGO Correction",
        "100% é neutro. 97% indica retirada de 3% de combustível. Uma leitura neutra não comprova malha aberta.",
    ),
    # Fase 6 — Transientes, ignição, VANOS e memória.
    (
        "TPSdot / MAPdot",
        "TPS DOT / MAP DOT",
        "Velocidade de variação da borboleta (%/s) e da pressão (kPa/s). Não são os valores absolutos dos sensores.",
    ),
    (
        "taeRates",
        "Tuning → Acceleration Enrichment → TPS based AE → Added",
        "Combustível extra por velocidade de abertura. A sobreposição com X-Tau pode mascarar a causa de um desvio.",
    ),
    (
        "m52XTauEnable",
        "M52 Advanced → Master Feature Switches, Failsafe & Rev Hyst → Wall-Wetting (X-Tau) Transients",
        "Modela combustível que adere ao duto e evapora depois. Um pico na abertura não prova erro de VE.",
    ),
    (
        "xtauPuddleFrac",
        "M52 Advanced → X-Tau Adhesion Fraction X (vs CLT) → Adhesion X (%)",
        "Fração do combustível que forma o filme na parede do duto, em função da temperatura do motor.",
    ),
    (
        "xtauEvapTime",
        "M52 Advanced → X-Tau Evaporation Tau (vs CLT) → Tau (ms)",
        "Tempo característico de evaporação do filme. Um Tau maior representa uma liberação mais lenta.",
    ),
    (
        "m52XTauCorrPct / accelEnrich",
        "M52 X-Tau Corr / Accel Enrich",
        "A correção X-Tau é neutra em 0%. O enriquecimento tradicional é neutro em 100%.",
    ),
    (
        "dfcoEnabled / dfcoMinCLT",
        "Tuning → Acceleration Enrichment → Deceleration Fuel Cutoff (DFCO) → Minimum engine temperature",
        "Temperatura mínima para o corte em desaceleração. Com DFCO ativo e PW zero, λ não serve para avaliar a VE.",
    ),
    (
        "m52ItbIgnVvtEnable",
        "M52 Advanced → Master Feature Switches, Failsafe & Rev Hyst → ITB Load on Ignition & VANOS",
        "Estende a carga ITB à ignição e ao VANOS. Trocar a unidade sem compatibilizar eixos e valores traz risco de detonação.",
    ),
    (
        "ignAlgorithm",
        "Spark → Spark Settings → Ignition load source",
        "Fonte de carga da ignição quando o modo ITB não substitui essa seleção. IgnitionLoad mostra a carga usada.",
    ),
    (
        "advTable1 / mapBins1",
        "Tuning → Spark Table → Ignition Load:",
        "Avanço antes do ponto morto superior. O teto do projeto é 28° em carga ≥ 85; isso não garante ausência de detonação.",
    ),
    (
        "knock_mode",
        "Spark → Knock Settings → Knock Mode",
        "Sem monitoramento ativo, a ausência de eventos no log não exclui detonação.",
    ),
    (
        "vvtLoadSource",
        "Accessories → VVT Control → Load source",
        "Fonte de carga da variação do comando de válvulas quando a carga ITB não substitui essa seleção.",
    ),
    (
        "vvtTable / loadBinsVVT",
        "Accessories → VVT Target/Duty → VVT Load:",
        "Mapa do VANOS. As oito linhas de carga são independentes das 16 linhas da tabela de ignição.",
    ),
    (
        "VANOS / vvtMode",
        "Accessories → VVT Control → VVT Mode",
        "Em On/Off, VVT1 Duty indica o comando elétrico. Não comprova a posição mecânica do comando de válvulas.",
    ),
    (
        "freeRAM / Burn",
        "Free memory",
        "SRAM livre em bytes. O piso do projeto é 250 B. Burn grava a EEPROM; a simulação de VE não grava a ECU.",
    ),
)
