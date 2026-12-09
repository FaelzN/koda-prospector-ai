# Arquitetura híbrida do KODA Prospector

A fila SQLite continua sendo a entrada do fluxo. Execute a pesquisa com a configuração do projeto. Este documento registra o desenho do piloto híbrido. A operação atual usa a [consolidação da Fase 2](koda-consolidation.md). Configuração da seleção da Fase 2 `"discovery": {"strategy": "phase2"}`.

## Descoberta, verificação e revisão

1. A descoberta reaproveita a ingestão original de catálogos, a busca autorizada da Fase 2 e a leitura do crawler original. Preserva o endereço cadastral, as sugestões públicas, os dados da empresa, as origens e os contatos extraídos. A ordem prioriza o endereço cadastral e candidatos com marca reconhecível.
2. A verificação reaproveita a comparação da Fase 2. Marca, município, telefone, endereço e razão social são comparados com as páginas do candidato. Um CNPJ idêntico ao do cadastro é evidência adicional. Marca em um domínio do cadastro, sem evidência adicional, deixa o vínculo pendente. Diretórios, redes sociais, mapas e páginas estacionadas não são aceitos como domínios oficiais. A lista de referências externas pode crescer à medida que novas fontes são identificadas.
3. A revisão mantém candidatos confirmados, rejeitados, inconclusivos, inacessíveis ou aguardando análise humana. Consulte `site_discovery.outcomes` no relatório JSON. Atualize o manifesto com novas fontes autorizadas e execute `refresh-discovery --ids ID` antes de retomar a pesquisa. Um resultado inconclusivo permanece disponível com suas páginas, sinais e motivos. Só uma declaração explícita em um perfil oficial já corroborado comprova ausência de site.

## Contatos e indicadores

Um contato candidato conserva a URL exata. Somente a confirmação do site permite usar a página como fonte oficial. O status de entrega permanece separado do vínculo. MX indica uma rota de e-mail do domínio. A existência da caixa exige evidência de entrega já disponível.

Para importar candidatos históricos, use um manifesto de descoberta por identidade, por exemplo `osm:node/123`, com `historical_contacts` contendo os campos `email` e `url`. Acrescente dados como `last_dns` e `original_checked_at` quando disponíveis. Mescle essas entradas ao manifesto do projeto e preserve as entradas atuais de busca. O arquivo de revisão do piloto é um manifesto desse formato. Contatos históricos são candidatos para revisão e ficam fora do preparo de campanhas.

O painel mostra empresas pesquisadas e únicas, domínios por status, e-mails publicados e com rota DNS, pendências, WhatsApp e empresas sem site oficial localizado. O mesmo domínio pode aparecer em mais de um status quando a atribuição diverge entre filiais ou empresas. Use o identificador da fila e os dados de endereço para distinguir unidades.

## Orçamento e instalação

O crawler faz uma leitura compartilhada entre descoberta e verificação. Há cache em memória de até 64 leituras completas por URL normalizada, com TTL padrão de 900 segundos. A evidência extraída é comparada novamente com cada empresa. Por padrão são avaliados até dois domínios distintos por empresa e três leituras por host em um processo. Defina `max_candidates` como 3 para admitir um terceiro candidato e `max_crawls_per_host` para ajustar o orçamento. O crawler conserva o timeout de seis segundos, o limite de páginas, a cadência por origem e a política de robots.txt. A fila admite uma nova tentativa com espera para indisponibilidade transitória. Limites explícitos do provedor encerram a busca naquela fonte conforme o procedimento da Fase 2.

Extraia a pasta `prospector` do ZIP para o diretório de skills escolhido. Use o banco e a configuração já existentes para preservar fila, histórico e CRM. Para validar a instalação, execute `python -m unittest discover -s prospector`. A pesquisa e o painel não iniciam envios. As etapas existentes de preparação, exportação e aprovação humana continuam na operação diária, com limite técnico de 150 aberturas por dia.
