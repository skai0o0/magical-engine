// Read the vocabulary and render a synthetic fixture with the matching llama.cpp build.
// This program never creates a model context or runs a model forward pass.
#include "chat.h"
#include "llama.h"

#include <exception>
#include <iomanip>
#include <iostream>
#include <memory>
#include <set>
#include <string>
#include <vector>

int main(int argc, char ** argv) {
    if (argc != 2) {
        std::cerr << "usage: token_boundary MODEL.gguf\n";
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
        const auto * vocab = llama_model_get_vocab(model.get());
        const auto templates = common_chat_templates_init(model.get(), "");
        common_chat_templates_inputs input;
        common_chat_msg instruction;
        instruction.role = "system";
        instruction.content = "Đánh giá NPC từ dữ liệu khả kiến. Chọn một nhãn.";
        common_chat_msg question;
        question.role = "user";
        question.content = "Fixture tổng hợp: ngoài cửa đang mưa. A: Chờ. B: Mở. C: Hỏi lại.";
        input.messages = {instruction, question};
        input.reasoning_format = COMMON_REASONING_FORMAT_DEEPSEEK;
        input.enable_thinking = true;
        const auto thinking = common_chat_templates_apply(templates.get(), input);
        input.enable_thinking = false;
        const auto direct = common_chat_templates_apply(templates.get(), input);
        const std::string prefix = direct.prompt.str() + "Kết quả:";
        const auto tokenize = [vocab](const std::string & text) {
            return common_tokenize(vocab, text, true, true);
        };
        const auto prefix_ids = tokenize(prefix);
        std::cout << "thinking changes rendered prompt: " << (thinking.prompt.str() != direct.prompt.str()) << '\n';
        std::cout << "generation prompt (thinking on): " << std::quoted(thinking.generation_prompt) << '\n';
        std::cout << "generation prompt (thinking off): " << std::quoted(direct.generation_prompt) << '\n';
        std::cout << "prefix tokens: " << prefix_ids.size() << ", first token: " << prefix_ids.at(0) << '\n';
        std::set<llama_token> candidate_ids;
        for (const std::string suffix : {" A", " B", " C"}) {
            auto ids = tokenize(prefix + suffix);
            if (ids.size() != prefix_ids.size() + 1) {
                std::cerr << "not one token after prefix: " << suffix << '\n';
                return 1;
            }
            const auto candidate = ids.back();
            ids.pop_back();
            if (ids != prefix_ids || !candidate_ids.insert(candidate).second
                    || common_token_to_piece(vocab, candidate) != suffix) {
                std::cerr << "changed prefix, duplicate token or nonmatching token piece: " << suffix << '\n';
                return 1;
            }
            std::cout << "candidate " << suffix << ": " << candidate << '\n';
        }
    } catch (const std::exception & error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
    return 0;
}
