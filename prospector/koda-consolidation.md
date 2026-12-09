# Consolidação da Fase 2

A Fase 2 é o mecanismo de todos os comandos diários de pesquisa. O fluxo mantém a fila, a deduplicação, a qualificação e as exportações para o CRM. As metas configuráveis são 500 empresas e 150 a 200 e-mails publicados por dia. O limite de 150 aberturas por dia continua condicionado ao provedor e à aprovação humana de cada mensagem.

A descoberta complementar conserva os candidatos públicos de catálogos, manifestos e provedores autorizados. O leitor do algoritmo original é reutilizado na revisão de até um candidato por ficha. Execute a revisão depois da Fase 2, em modo separado.

```console
python prospector/koda.py --config closer/koda.json --db closer/koda.sqlite run --out closer/pesquisa.json
python prospector/koda.py --config closer/koda.json --db closer/koda.sqlite review-selective --limit 20 --out closer/revisao.json
```

A seleção começa pelas fichas sem vínculo confirmado que têm página lida e telefone ou endereço. Um candidato de baixa afinidade pode ser consultado quando a ficha tem ambos. A revisão confere sinais independentes do cadastro com as páginas públicas. O JSON preserva os motivos, as páginas, os contatos e as ocorrências. Use o relatório para avaliar vínculos antes de reaproveitá-los no CRM. O comando de revisão gera um arquivo e deixa o resultado original do lead disponível para auditoria.

O cache SQLite de evidências fica ao lado da fila com o sufixo `.evidence.sqlite`. A chave preserva host, caminho e parâmetros funcionais. Remove rastreadores conhecidos e fragmentos. `discovery.evidence_ttl_seconds` controla a validade das páginas, 86.400 por padrão. A validade de robots.txt é limitada a uma hora. Use `discovery.refresh_evidence` em uma execução de atualização. Cada reutilização verifica as regras de acesso vigentes no cache. Erros HTTP, bloqueios e falhas transitórias não substituem evidência válida. O armazenamento contém somente respostas públicas bem-sucedidas e fica separado do CRM.

O resultado registra publicação, rota DNS, caixa individual confirmada por evidência de entrega e falha definitiva em campos separados. Nas fichas revisadas, uma publicação no domínio candidato pode permanecer com vínculo pendente. DNS pode confirmar a rota de e-mail do domínio. Confirmação de caixa depende de evidência individual.

Instale a pasta `prospector` do ZIP no diretório de skills desejado. A configuração e o banco da operação podem continuar nos caminhos existentes. Para testar o pacote, execute `python -m unittest discover -s prospector`.
