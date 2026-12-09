# KODA Prospector AI

Skill para pesquisar empresas em fontes públicas, identificar sites oficiais e preparar prospecção comercial com evidências. As mensagens ficam sujeitas à aprovação humana do destinatário e do texto completo.

## O que mudou na Fase 4

- A Fase 2 é o padrão da pesquisa diária. O fluxo distingue site oficial, mapas, redes sociais e diretórios.
- A confirmação compara marca, endereço e telefone do cadastro com páginas oficiais. Candidatos inconclusivos com evidência adicional podem passar por revisão seletiva.
- O cache SQLite reutiliza páginas públicas entre execuções. A validade é configurável, e a renovação pode ser solicitada na configuração.
- A auditoria registra a URL de publicação e distingue rota DNS, confirmação individual de caixa postal e falhas definitivas.
- A fila permite retomar a pesquisa. A deduplicação considera a identidade da empresa, o endereço e o histórico disponível. A aprovação de cada mensagem e o teto técnico de 150 aberturas diárias permanecem no fluxo, sujeitos ao provedor.

Em um piloto com 100 fichas inéditas, a Fase 2 confirmou seis domínios e encontrou dois e-mails comerciais publicados. A revisão seletiva avaliou três casos, reaproveitou dez evidências, fez uma requisição adicional e não acrescentou contatos confirmados. Esses resultados descrevem a amostra do piloto.

## Baixar e instalar

1. No GitHub, selecione **Code → Download ZIP**.
2. Extraia a pasta `prospector` para o diretório de skills do Codex.
3. Copie `prospector/koda.example.json` para a configuração do seu projeto e adicione fontes públicas autorizadas.
4. Use `$prospector` com o nicho, a região, o volume e a oferta.

O fluxo de pesquisa usa Python 3.10 ou posterior e SQLite da biblioteca padrão.

```text
python -m unittest discover -s prospector
```

Leia o [guia de operação](prospector/koda-operation.md) e a [documentação da Fase 4](prospector/koda-consolidation.md) para configurar a fila, o cache e a revisão. O pacote usa a [licença MIT](LICENSE).
