// Build against the same llama.cpp source and libraries as the attested runtime.
// The GGUF may contain metadata only. No model context or forward pass is created.
#include "chat.h"
#include "llama.h"

#include <iostream>
#include <memory>
#include <string>

int main(int argc, char ** argv) {
    if (argc != 2) {
        return 2;
    }
    llama_backend_init();
    auto params = llama_model_default_params();
    params.vocab_only = true;
    params.n_gpu_layers = 0;
    std::unique_ptr<llama_model, decltype(&llama_model_free)> model(
        llama_model_load_from_file(argv[1], params), llama_model_free);
    if (!model) {
        return 1;
    }
    try {
        std::string line;
        std::getline(std::cin, line);
        const auto body = common_json::parse(line);
        if (body.at("stream").get<bool>()
                || body.at("reasoning_effort").get<std::string>() != "none"
                || body.at("preserve_thinking").get<bool>()
                || body.at("reasoning_budget_tokens").get<int>() != 0
                || body.at("chat_template_kwargs").at("enable_thinking").get<bool>()
                || body.at("response_format").at("type").get<std::string>() != "json_schema") {
            return 2;
        }
        const auto * vocab = llama_model_get_vocab(model.get());
        const auto * source = llama_model_chat_template(model.get(), nullptr);
        if (!source) {
            return 1;
        }
        const auto templates = common_chat_templates_init(model.get(), "");
        common_chat_templates_inputs input;
        // Verified gateway preserves messages/schema, maps none to off and sets preserve_thinking=false.
        // At the pinned runtime off disables thinking without adding an unsupported template kwarg.
        input.messages = common_chat_msgs_parse_oaicompat(body.at("messages"));
        input.reasoning_format = COMMON_REASONING_FORMAT_DEEPSEEK;
        input.enable_thinking = false;
        input.chat_template_kwargs = {{"enable_thinking", "false"}, {"preserve_thinking", "false"}};
        input.json_schema = body.at("response_format").at("json_schema").at("schema").dump();
        const common_chat_session chat(templates.get(), vocab, input);
        const auto tokens = common_tokenize(vocab, chat.prompt().str(), true, true);
        const common_json result = {{"tokens", tokens.size()}, {"template", std::string(source)}};
        std::cout << result.dump() << '\n';
        return 0;
    } catch (const std::exception &) {
        return 1;
    }
}
