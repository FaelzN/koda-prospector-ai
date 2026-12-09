# Operação KODA

## Primeira execução

Use Python 3.10+ e SQLite incluído no Python. O código usa somente a biblioteca padrão. O Pipeline vizinho continua sendo usado quando instalado. O ZIP inclui uma cópia compatível para uso isolado. O ZIP contém a pasta `prospector`; extraia-a no diretório de skills do Codex. Mantenha o SQLite, a configuração de operação, as evidências e os relatórios fora da pasta instalada. Eles são dados da operação.

Copie `koda.example.json` para o projeto, configure as fontes e rode:

```text
python <skill>/koda.py --config closer/koda.json --db closer/koda.sqlite --crm closer/pipeline.json --evidence closer/gmail-evidence.json run --out closer/koda-dia.json
```

A mesma linha retoma os cursores e empresas pendentes. Abra o HTML gerado ao lado do JSON. Use `report` em vez de `run` para atualizar somente o painel. O dia padrão é Brasília. `--day` permite gerar relatórios históricos. O script encerra quando alcança ambos os alvos, esgota fontes, aguarda uma janela longa de retry ou alcança um orçamento de passos. Reexecutar reaproveita a fila. Se o dia virar, rode de novo com o dia padrão. O processo só continua enquanto existir uma instância em execução. Use um agendador da operação caso queira iniciar sessões automaticamente.

## Fontes e paginação

A [descoberta de sites oficiais](koda-discovery.md) separa mapas, perfis e diretórios e valida o domínio antes de liberar contatos. Use o manifesto de pesquisa ou uma API autorizada para os cadastros sem site.

Cada entrada em `searches` representa um lote ou recorte. Divida buscas por nicho, município, bairro ou região. O agente do Codex pode descobrir fontes permitidas com pesquisa pública e preparar manifestos com as evidências. O processo continua pelas páginas e por outros recortes enquanto faltar a meta de empresas ou a meta mínima de e-mails elegíveis.

Use `overpass` para consultar OpenStreetMap em um servidor próprio ou autorizado para esta carga. Configure `endpoint`, `provider`, `storage_authorized: true`, `element` (`node`, `way` ou `relation`), `bbox` na ordem sul, oeste, norte, leste e `tag`/`value` do segmento. Exemplo de segmento: `amenity=dentist`. Use recortes limitados e uma cadência compatível com o servidor. O cursor usa o ID ascendente de cada tipo. Guarde a atribuição dos colaboradores do OpenStreetMap e observe a ODbL. O endereço vindo apenas do mapa permanece sem publicação oficial confirmada.

- `csv`: arquivo autorizado para armazenamento. Use `name`, `who`, `title`, `phone`, `whatsapp`, `email`, `website`, `instagram`, `linkedin`, `address`, `city`, `state`, `type`, `maps`, `source_url` e `source_id`, conforme disponíveis. Apenas `name` é obrigatório.
- `pages`: arquivo JSON de páginas no formato mostrado em `koda.pages.example.json`. Cada página contém `items` com as mesmas colunas e `next_cursor`. A primeira chave é `first`. É o ponto de integração com pesquisa pública feita no Codex e com diretórios autorizados.
- `directory`: fonte HTTPS licenciada para uso e armazenamento. Exige `provider`, `endpoint` e `storage_authorized: true`. O provedor recebe `query`, `city`, `state`, `cursor` e `limit`; retorna `{"items": [...], "next_cursor": "..."}`. Se houver credenciais, use `token_env` com o nome da variável. O token nunca entra na configuração ou nos relatórios. Em erro transitório, a fila aplica backoff e respeita Retry-After. 401/403 param o recorte. Cursores repetidos, páginas inválidas e orçamento encerrado ficam no log.

Use `fields_trusted: true` apenas depois de confirmar o responsável e o cargo em fonte oficial. Para um e-mail conferido em página pública que o crawler não consegue ler, informe o endereço literal e `official_email_url` da página oficial identificada. Guarde a referência de cada empresa. Use links fornecidos de Google Maps como referência. Links gerados pelo Prospector são buscas cuja associação ainda precisa ser confirmada. A fila não importa conteúdo da Places API. A política de armazenamento do provedor vale também para dados coletados manualmente.

## Triagem, IA e envio

1. Leia os perfis comerciais públicos e o site consultado. Verifique que os perfis representam a empresa antes de aproveitar links, contatos ou sinais. Para qualificar o conteúdo do Instagram, use `instagram_reviews` por `source_id`, com o URL exato observado, uma observação factual e 0–10 pontos. Para sinais públicos de investimento use `investment_signals` com `source` e `observation` por `source_id`. Sinais públicos não revelam orçamento. Use `check_dmarc` apenas para diagnosticar configuração DNS. O código não presume reputação a partir do MX ou do DMARC.
2. Faça a análise qualitativa no Codex usando as páginas, os canais, os fatores de pontuação e as oportunidades do JSON. Se a identificação do decisor for incerta, escreva à equipe. Use uma observação concreta, indique um serviço pertinente da KODA e proponha um passo simples. Registre a página efetivamente consultada e inclua identificação e opção de recusa. Quando faltar evidência para personalizar, pesquise antes de preparar. A IA nesta etapa é o próprio Codex. O script não chama outro modelo.
3. Exporte o Gmail Empresa em leitura com o procedimento de `email-audit.md`. Inclua somente eventos relevantes à operação, com endereço exato, data ISO, diagnóstico SMTP quando houver e URL ou ID da mensagem. O KODA também reconhece `opt_out`, `declined`, `interested` e `meeting`; registre interesse apenas com resposta positiva explícita e reunião quando confirmada. Atualize as recusas na supressão pelo fluxo do Pipeline. Resposta, recusa, descadastro, falha e histórico prévio bloqueiam novas aberturas; encaminhe respostas ao fluxo existente de CRM/follow-up.
4. Use `prepare --messages mensagens.json` com `--crm` e `--evidence`. Cada item tem `business` (ID do relatório), `recipient`, `subject`, `body` e `source_url`. Produza os textos no Codex e mostre o destinatário e a mensagem ao usuário. A preparação salva localmente até 150 textos por dia, sem criar rascunhos no Gmail. Um endereço e uma empresa entram uma única vez. Inconclusivos, inválidos e temporários ficam fora dessa fila.
5. Só depois do aceite da mensagem exata, para a mesma conta de envio e fila SQLite, faça `preflight --draft ID --message mensagem.json --approval yes --provider-remaining N --daily-limit N` com CRM e evidências atualizadas. O preflight reserva um lugar persistente e não envia. Use o menor limite permitido pela conta e pela saúde da campanha. Faça uma operação por vez e registre no Pipeline apenas após confirmação do Gmail. Na dúvida sobre uma tentativa, confirme o estado no Gmail antes de seguir. A reserva impede novo preflight para o mesmo texto. Após uma reserva sem envio, revise o caso antes de reabrir o contato. O KODA contabiliza CRM, Gmail e reservas de forma conservadora e pode parar abaixo do teto.
6. Para liberar uma reserva, confirme no Gmail que a mensagem não saiu e atualize as evidências. Use `release --draft ID --confirmed-unsent` com CRM e evidências atuais. Uma abordagem enviada ou bloqueada segue protegida.
7. Restrinja a coleta ao necessário para a prospecção, mantenha a origem, documente finalidade e base aplicável, e respeite recusa e retenção. Os históricos de CRM e Gmail só são lidos pelo KODA. A atualização da supressão e o registro de envio continuam nos fluxos existentes.

**E-mail publicado** significa que a grafia veio de fonte oficial e o domínio tem rota, com caixa ainda sem evidência de entrega. As outras classificações são verificado, inválido, inconclusivo e falha temporária. Um envio sem retorno não comprova entrega. As conversões do painel usam interseções da coorte do dia; denominadores vazios aparecem em branco. A enumeração de envios, respostas e reuniões depende da evidência importada.

Para integrar os leads escolhidos com o Pipeline, use `export-ranked --ids 1 2 --out closer/koda-escolhidos.json` com CRM e evidências atuais. Confira o arquivo e use o comando legado `leads.py add --leads closer/koda-escolhidos.json --top N` somente para os contatos selecionados. O exportador não altera o CRM.

Mudanças em arquivos CSV ou manifestos geram uma nova revisão na fila. Não reordene um arquivo durante a leitura. O cursor anterior é preservado e a versão que mudou é sinalizada.
